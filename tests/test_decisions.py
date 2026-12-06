import asyncio
import json
from unittest.mock import create_autospec

import httpx2
import pytest
from pydantic import BaseModel, JsonValue
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.models.decision import DecisionModel, DecisionResponse
from pydantic_ai.models.typesafe import TypeSafeModel
from pydantic_ai.providers.typesafe import TypeSafeProvider

from cara.llms import Choice, ChoiceAnswer, DecisionClient


class _TicketDecision(BaseModel):
    department: ChoiceAnswer
    urgency: ChoiceAnswer


class _DepartmentDecision(BaseModel):
    department: ChoiceAnswer


def test_jev_returns_the_typed_output_from_one_request() -> None:
    state: dict[str, JsonValue] = {"message": "I was charged twice and need a refund."}
    department = Choice(
        "Which team handles the request?",
        options={"billing": "Payments", "technical": "Product support"},
    )
    urgency = Choice(
        "When is a response needed?",
        options={"routine": "During business hours", "urgent": "Immediately"},
    )
    requests: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200,
            json={
                "model": "jev-test",
                "usage": {"input_tokens": 30, "output_tokens": 8},
                "answers": {
                    "department": {
                        "type": "choice",
                        "choice": "billing",
                        "confidence": 0.9,
                        "probabilities": {"billing": 0.9, "technical": 0.1},
                    },
                    "urgency": {
                        "type": "choice",
                        "choice": "routine",
                        "confidence": 0.8,
                        "probabilities": {"routine": 0.8, "urgent": 0.2},
                    },
                },
            },
        )

    async def run() -> _TicketDecision:
        transport = httpx2.MockTransport(respond)
        async with (
            asyncio.timeout(5),
            httpx2.AsyncClient(transport=transport) as http_client,
        ):
            provider = TypeSafeProvider(
                api_key="test-key",
                base_url="https://decisions.example",
                http_client=http_client,
            )
            decision_model = TypeSafeModel("jev-test", provider=provider)
            decision_client = DecisionClient(decision_model)
            return await decision_client.decide(
                state=state,
                output_type=_TicketDecision,
                questions={"department": department, "urgency": urgency},
            )

    result = asyncio.run(run())
    assert result.department.choice == "billing"
    assert result.department.probabilities == {"billing": 0.9, "technical": 0.1}
    assert result.urgency.choice == "routine"
    assert result.urgency.confidence == 0.8
    (request,) = requests
    assert request.method == "POST"
    assert str(request.url) == "https://decisions.example/v1/systemone"
    assert request.headers["Authorization"] == "Bearer test-key"
    assert json.loads(request.content) == {
        "model": "jev-test",
        "state": state,
        "questions": {
            "department": {
                "type": "choice",
                "instructions": department.instructions,
                "criteria": department.options,
            },
            "urgency": {
                "type": "choice",
                "instructions": urgency.instructions,
                "criteria": urgency.options,
            },
        },
    }


def test_wrong_question_name_fails_before_requesting_a_decision() -> None:
    decision_model = create_autospec(DecisionModel, instance=True)
    decision_client = DecisionClient(decision_model)
    question = Choice(
        "Which team handles the request?", options={"billing": "Payments"}
    )

    async def run() -> None:
        async with asyncio.timeout(5):
            await decision_client.decide(
                state="Duplicate charge",
                output_type=_DepartmentDecision,
                questions={"urgency": question},
            )

    with pytest.raises(ValueError, match="question for each output field: department"):
        asyncio.run(run())

    decision_model.decide.assert_not_awaited()


def test_rejects_a_model_choice_outside_the_offered_options() -> None:
    decision_model = create_autospec(DecisionModel, instance=True)
    decision_model.settings = None
    answer = ChoiceAnswer(
        choice="sales", confidence=0.9, probabilities={"billing": 1.0}
    )
    decision_model.decide.return_value = DecisionResponse(
        model_name="jev-test", answers={"department": answer}
    )
    decision_client = DecisionClient(decision_model)
    question = Choice(
        "Which team handles the request?", options={"billing": "Payments"}
    )

    async def run() -> None:
        async with asyncio.timeout(5):
            await decision_client.decide(
                state="Duplicate charge",
                output_type=_DepartmentDecision,
                questions={"department": question},
            )

    with pytest.raises(UnexpectedModelBehavior, match="Unrecognized option 'sales'"):
        asyncio.run(run())
