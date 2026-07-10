import asyncio
import sys
from dotenv import load_dotenv
load_dotenv()

from app.agent import app as adk_app
from google.adk.runners import InMemoryRunner
from google.genai import types


async def main():
    runner = InMemoryRunner(app=adk_app)
    session = await runner.session_service.create_session(
        app_name="app", user_id="cli-user"
    )
    session_id = session.id
    print(f"Created Session ID: {session_id}")

    # 1. Trigger the review flow (>= $100)
    print("\n=== STEP 1: Sending claim for $120 ===")
    user_msg_1 = types.Content(
        role="user",
        parts=[types.Part.from_text(text="claim: $120 for hardware components")]
    )

    interrupted = False
    async for event in runner.run_async(
        user_id="cli-user",
        session_id=session_id,
        new_message=user_msg_1
    ):
        # Print text content emitted by nodes
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.text:
                    print(f"[{event.author}]: {part.text}")
        
        # Check if the runner yielded a RequestInput (which halts execution)
        if event.actions and event.actions.requested_auth_configs:
            # Under the hood, RequestInput might be sent via requested_auth_configs or another field
            print(f"Event Actions: {event.actions}")

        # Check for requested confirmations / inputs
        if event.partial is False:
            print(f"Processed Event from {event.author}")

    # Let's inspect active session interrupts
    session_status = await runner.session_service.get_session(
        app_name="app", user_id="cli-user", session_id=session_id
    )
    
    # Let's check session events to find the interrupt
    print("\n--- Session Events ---")
    active_invocation_id = None
    for ev in session_status.events:
        print(f"Event author={ev.author}, invocation_id={ev.invocation_id}")
        if ev.get_function_calls():
            print(f"  Function calls: {[fc.name for fc in ev.get_function_calls()]}")
            for fc in ev.get_function_calls():
                if fc.name == "adk_request_input":
                    active_invocation_id = ev.invocation_id
                    print(f"  Interrupt payload: {fc.args}")

    if not active_invocation_id:
        print("Error: No active interrupt / request_input call found in history!")
        sys.exit(1)

    # 2. Resume the session with approval
    print("\n=== STEP 2: Resuming with 'approve' decision ===")
    # Construct a function response matching the requested input
    resume_msg = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    name="adk_request_input",
                    id="decision",  # MUST match the interrupt_id
                    response={"decision": "approve"}
                )
            )
        ]
    )

    async for event in runner.run_async(
        user_id="cli-user",
        session_id=session_id,
        invocation_id=active_invocation_id,
        new_message=resume_msg
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.text:
                    print(f"[{event.author}]: {part.text}")

    print("\n=== Programmatic verification finished successfully! ===")


if __name__ == "__main__":
    asyncio.run(main())
