import requests
import json
from django.conf import settings
from core.registry import TaskRegistry

SYSTEM_PROMPT = f"""{TaskRegistry.build_system_prompt()}
Rules:
- ALWAYS use tools when appropriate. Never respond with text unless explicitly asked for a summary.
- If unsure which module handles a request, choose the most relevant one.
- Include a "final_response" field in every tool_call result for user display."""

def process_user_input(user_text: str, max_steps=5):
    """Process user input with proper multi-step tool calling"""
    tools = TaskRegistry.get_all_tools()
    
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_text}
    ]
    
    step = 0
    
    while step < max_steps:
        step += 1
        
        payload = {
            "model": getattr(settings, 'LLAMA_MODEL', 'llama3.1'),  # Configurable!
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.2
        }

        try:
            resp = requests.post(settings.LLAMA_CPP_URL, json=payload)
            data = resp.json()
            
            assistant_message = data["choices"][0]["message"]
            messages.append(assistant_message)
            
            tool_calls = assistant_message.get("tool_calls", [])
            
            if not tool_calls:
                # LLM is done - return final response
                return {
                    "status": "success",
                    "message": assistant_message.get("content", "Task completed"),
                    "steps": step
                }
            
            # Execute ALL tool calls (not just the first one!)
            for tool_call in tool_calls:
                function_name = tool_call["function"]["name"]
                arguments = json.loads(tool_call["function"]["arguments"])
                
                result = TaskRegistry.execute(function_name, arguments)
                
                # Add tool results to conversation history
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": json.dumps(result)
                })
            
        except Exception as e:
            return {"error": f"LLM processing failed at step {step}: {str(e)}"}
    
    return {"status": "max_steps_reached", "message": f"Reached max steps ({max_steps})"}

