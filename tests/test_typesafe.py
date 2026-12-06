import asyncio
import json

import httpx2
import pytest
from typesafe_sdk import Choice, Noul, Score

from cara.llms import SystemOneSettings, open_system_one


def test_system_one_returns_typed_answers_to_a_batch_of_questions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    settings = SystemOneSettings.model_validate(
        {"model": "decision-test", "base_url": "https://decisions.example"}
    )
    state = {"message": "I was charged twice and need a refund."}
    department = Choice(criteria={"billing": None, "technical": None})
    refund = Noul(instructions="Does the customer want a refund?")
    urgency = Score(criteria=["can wait", "needs attention"])

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://decisions.example/v1/systemone"
        assert request.headers["Authorization"] == "Bearer test-key"
        assert json.loads(request.content) == {
            "model": "decision-test",
            "state": state,
            "questions": {
                "department": {
                    "type": "choice",
                    "criteria": {"billing": None, "technical": None},
                },
                "refund": {
                    "type": "noul",
                    "instructions": "Does the customer want a refund?",
                },
                "urgency": {
                    "type": "score",
                    "criteria": ["can wait", "needs attention"],
                },
            },
        }
        return httpx2.Response(
            200,
            json={
                "model": "decision-test-1",
                "usage": {"input_tokens": 30, "output_tokens": 8},
                "answers": {
                    "department": {
                        "type": "choice",
                        "choice": "billing",
                        "confidence": 0.9,
                        "probabilities": {"billing": 0.9, "technical": 0.1},
                    },
                    "refund": {"type": "noul", "noul": 0.95},
                    "urgency": {
                        "type": "score",
                        "score": 0.8,
                        "confidence": 0.8,
                        "legend": {"0": "can wait", "1": "needs attention"},
                        "probabilities": {"0": 0.2, "1": 0.8},
                    },
                },
            },
        )

    async def run() -> None:
        transport = httpx2.MockTransport(respond)
        async with (
            asyncio.timeout(5),
            open_system_one(settings, transport=transport) as model,
        ):
            result = await model.decide(
                state, {"department": department, "refund": refund, "urgency": urgency}
            )

        assert result.model == "decision-test-1"
        assert result.usage.input_tokens == 30
        assert result.choices["department"].choice == "billing"
        assert result.choices["department"].confidence == 0.9
        assert result.nouls["refund"].noul == 0.95
        assert result.scores["urgency"].score == 0.8

    asyncio.run(run())
