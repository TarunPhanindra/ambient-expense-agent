# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from pydantic import BaseModel, Field

from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.apps import App, ResumabilityConfig
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.models import Gemini
from google.adk.workflow import Workflow, node
from google.genai import types


# 1. Schemas
class ExpenseInput(BaseModel):
    amount: float = Field(description="The numeric amount of the expense claim, e.g. 45.00")
    description: str = Field(description="A description of what the expense was for, e.g. office supplies")


class ExpenseResult(BaseModel):
    approved: bool = Field(description="Whether the expense claim has been approved")
    reason: str = Field(description="The reason for the approval or denial decision")
    amount: float = Field(description="The amount of the expense claim")
    description: str = Field(description="A description of what the expense was for")


# 2. Nodes
# Using the latest available model: gemini-3.5-flash
parser_agent = LlmAgent(
    name="parser_agent",
    model=Gemini(model="gemini-3.5-flash"),
    instruction=(
        "You are an expense parser. Extract the expense amount and description from the user's request. "
        "Make sure to extract the amount as a float and the description as a string."
    ),
    output_schema=ExpenseInput,
)


def route_expense(node_input: ExpenseInput) -> Event:
    """Routes the expense to either auto-approval or manual review based on the amount."""
    if node_input.amount < 100.0:
        return Event(output=node_input, route="auto")
    else:
        return Event(output=node_input, route="review")


def auto_approve(node_input: ExpenseInput):
    """Automatically approves expenses under $100."""
    result = ExpenseResult(
        approved=True,
        reason="Expense is under $100 and was automatically approved.",
        amount=node_input.amount,
        description=node_input.description
    )
    # Emit content event for display
    yield Event(content=types.Content(
        role="model",
        parts=[types.Part.from_text(
            text=f"✅ AUTO-APPROVED: Claim for ${node_input.amount:.2f} ({node_input.description}) has been approved."
        )]
    ))
    yield Event(output=result)


@node(rerun_on_resume=True)
async def review_agent(ctx: Context, node_input: ExpenseInput):
    """Triggers a human-in-the-loop review for expenses $100 or more."""
    if not ctx.resume_inputs or "decision" not in ctx.resume_inputs:
        yield Event(content=types.Content(
            role="model",
            parts=[types.Part.from_text(
                text=f"⚠️ PENDING REVIEW: Claim for ${node_input.amount:.2f} ({node_input.description}) is $100 or more and requires review."
            )]
        ))
        yield RequestInput(
            interrupt_id="decision",
            message=f"Please approve or deny the expense of ${node_input.amount:.2f} for '{node_input.description}'."
        )
        return

    # User provided decision upon resuming
    decision = ctx.resume_inputs["decision"]
    if isinstance(decision, dict):
        decision_str = decision.get("decision") or decision.get("response") or str(decision)
    else:
        decision_str = str(decision)

    decision_str = decision_str.strip().lower()
    approved = "approve" in decision_str or "yes" in decision_str or "ok" in decision_str
    status_str = "Approved" if approved else "Denied"
    status_emoji = "✅" if approved else "❌"

    result = ExpenseResult(
        approved=approved,
        reason=f"Expense was manually {status_str.lower()} by the reviewer.",
        amount=node_input.amount,
        description=node_input.description
    )
    yield Event(content=types.Content(
        role="model",
        parts=[types.Part.from_text(
            text=f"{status_emoji} {status_str.upper()}: Claim for ${node_input.amount:.2f} was {status_str.lower()}."
        )]
    ))
    yield Event(output=result)


# 3. Graph Workflow
root_agent = Workflow(
    name="expense_workflow",
    edges=[
        ("START", parser_agent),
        (parser_agent, route_expense),
        (route_expense, {"auto": auto_approve, "review": review_agent}),
    ]
)

app = App(
    root_agent=root_agent,
    name="app",
    resumability_config=ResumabilityConfig(is_resumable=True),
)
