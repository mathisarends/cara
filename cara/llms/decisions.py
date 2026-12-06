from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Self, cast

from pydantic import BaseModel, JsonValue
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.models import check_allow_model_requests
from pydantic_ai.models.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
)

from cara.extras import Extra, require_extra


@dataclass(frozen=True, slots=True)
class Choice:
    """A question with named options and descriptions for the model."""

    instructions: str
    options: Mapping[str, str] = field(kw_only=True)


class DecisionClient:
    """Ask a decision model for one typed choice per output field."""

    def __init__(self, decision_model: DecisionModel) -> None:
        self._decision_model = decision_model

    @classmethod
    def jev(cls, model_name: str = "jev-latest") -> Self:
        """Use Jev with the credentials and endpoint from the environment."""
        require_extra(Extra.TYPESAFE, "Jev decision models")
        from pydantic_ai.models.typesafe import TypeSafeModel

        decision_model = TypeSafeModel(model_name)
        return cls(decision_model)

    async def decide[Output: BaseModel](
        self,
        *,
        state: JsonValue,
        output_type: type[Output],
        questions: Mapping[str, Choice],
    ) -> Output:
        """Evaluate all named choices together and validate the resulting output."""
        choices = _choice_questions(output_type, questions)
        request = DecisionRequest(state=state, questions=dict(choices))
        settings = cast(DecisionModelSettings, self._decision_model.settings or {})
        check_allow_model_requests()
        async with self._decision_model:
            response = await self._decision_model.decide(request, settings)

        if response.answers.keys() != choices.keys():
            raise UnexpectedModelBehavior(
                "Decision answers must match the question names"
            )
        for name, question in choices.items():
            _validate_choice(name, question, response.answers[name])
        return output_type.model_validate(
            response.answers, by_alias=False, by_name=True
        )


def _choice_questions(
    output_type: type[BaseModel], questions: Mapping[str, Choice]
) -> dict[str, ChoiceQuestion]:
    fields = output_type.model_fields
    if not questions or questions.keys() != fields.keys():
        raise ValueError(
            f"Expected a question for each output field: {', '.join(fields)}"
        )

    choices: dict[str, ChoiceQuestion] = {}
    for name, question in questions.items():
        if fields[name].annotation is not ChoiceAnswer:
            raise ValueError(f"Output field {name!r} must use ChoiceAnswer")
        if not question.options:
            raise ValueError(f"Question {name!r} needs at least one option")
        choices[name] = ChoiceQuestion(
            instructions=question.instructions, criteria=dict(question.options)
        )
    return choices


def _validate_choice(
    name: str, question: ChoiceQuestion, answer: DecisionAnswer
) -> None:
    if not isinstance(answer, ChoiceAnswer):
        raise UnexpectedModelBehavior(f"Expected a choice answer for {name!r}")
    if answer.choice not in question.criteria:
        raise UnexpectedModelBehavior(
            f"Unrecognized option {answer.choice!r} for {name!r}"
        )
    if answer.probabilities.keys() != question.criteria.keys():
        raise UnexpectedModelBehavior(
            f"Probabilities for {name!r} must cover its options"
        )
    scores = (answer.confidence, *answer.probabilities.values())
    if any(not 0 <= score <= 1 for score in scores):
        raise UnexpectedModelBehavior(
            f"Confidence and probabilities for {name!r} must be in [0, 1]"
        )
