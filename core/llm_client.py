import requests
import json
from django.conf import settings
from core.registry import TaskRegistry
from core.models import Task
import logging

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = f"""{TaskRegistry.build_system_prompt()}
Rules:
- ALWAYS use tools when appropriate. Never respond with text unless explicitly asked for a summary.
- If unsure which module handles a request, choose the most relevant one.
- Include a "final_response" field in every tool_call result for user display."""


def process_task(task: Task):
    """
    Processes a Task instance from the database.
    This function is called by the background worker.
    """
    try:
        # Initialize conversation history if it's empty
        if not task.conversation_history:
            task.conversation_history = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": task.user_input}
            ]
            task.step = 0
            task.save(update_fields=['conversation_history', 'step'])

        tools = TaskRegistry.get_all_tools()

        while task.step < task.max_steps:
            task.step += 1
            task.save(update_fields=['step', 'updated_at'])

            # Send request to LLM
            payload = {
                "model": getattr(settings, 'LLAMA_MODEL', 'llama3.1'),
                "messages": task.conversation_history,
                "tools": tools,
                "tool_choice": "auto",
                "temperature": 0.2
            }

            logger.info(f"Task {task.id} Step {task.step}: Sending to LLM...")
            resp = requests.post(settings.LLAMA_CPP_URL, json=payload, timeout=120)
            data = resp.json()

            assistant_message = data["choices"][0]["message"]
            task.conversation_history.append(assistant_message)

            tool_calls = assistant_message.get("tool_calls", [])

            if not tool_calls:
                # LLM is done
                task.status = Task.STATUS_SUCCESS
                task.result_message = assistant_message.get("content", "Task completed")
                task.conversation_history.append({"role": "assistant", "content": task.result_message})
                task.save()
                logger.info(f"Task {task.id} completed successfully.")
                return

            # Execute tools
            for tool_call in tool_calls:
                function_name = tool_call["function"]["name"]
                arguments = json.loads(tool_call["function"]["arguments"])

                # Execute the tool
                result = TaskRegistry.execute(function_name, arguments)

                # Add tool result to history
                tool_result_message = {
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": json.dumps(result)
                }
                task.conversation_history.append(tool_result_message)

            # Save progress after each step
            task.save(update_fields=['conversation_history', 'updated_at'])

        # Loop finished but no success
        task.status = Task.STATUS_ERROR
        task.result_message = f"Reached max steps ({task.max_steps}) without completion."
        task.save()
        logger.warning(f"Task {task.id} reached max steps.")

    except Exception as e:
        task.status = Task.STATUS_ERROR
        task.result_message = f"Processing failed: {str(e)}"
        task.save()
        logger.exception(f"Task {task.id} failed: {e}")


def process_user_input(user_text: str, max_steps=5):
    """
    Legacy function for synchronous calls (if needed).
    For background processing, use core.queue.submit_task.
    """
    # This is a wrapper to keep backward compatibility if you ever need sync processing
    task = Task.objects.create(
        user_input=user_text,
        max_steps=max_steps,
        status=Task.STATUS_PROCESSING  # Start as processing since we are doing it now
    )
    process_task(task)

    if task.status == Task.STATUS_SUCCESS:
        return {"status": "success", "message": task.result_message}
    else:
        return {"status": "error", "message": task.result_message}