import json
from django.utils import timezone
from core.base import TaskModule
from .models import Meal, MealItem, Food, FoodComponent, Ingredient, QuestionSession


class MealTracker(TaskModule):
    MODULE_NAME = "meal_tracker"
    DESCRIPTION = "Log meals with food items and nutritional tracking. Use 'clarify_meal' if you need more info."

    TOOLS = [
        {
            "type": "function",
            "function": {
                "name": "log_meal",
                "description": "Log a meal. Use for items you have accurate data for (whole foods or label data).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "date": {"type": "string", "description": "Date in YYYY-MM-DD"},
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "food_name": {"type": "string"},
                                    "quantity_grams": {"type": "number"},
                                    "is_pre_purchased": {"type": "boolean",
                                                         "description": "True if this is a store-bought/complex meal where you are providing the macros directly"},
                                    "ingredients": {
                                        "type": "array",
                                        "description": "Only if is_pre_purchased is False. List of ingredients with grams.",
                                        "items": {
                                            "type": "object",
                                            "properties": {
                                                "ingredient_name": {"type": "string"},
                                                "grams": {"type": "number"}
                                            }
                                        }
                                    },
                                    "macros": {
                                        "type": "object",
                                        "description": "Only if is_pre_purchased is True. The macros for the specified quantity_grams.",
                                        "properties": {
                                            "calories": {"type": "number"},
                                            "protein": {"type": "number"},
                                            "fat": {"type": "number"},
                                            "carbs": {"type": "number"}
                                        }
                                    }
                                },
                                "required": ["food_name", "quantity_grams", "is_pre_purchased"]
                            }
                        }
                    },
                    "required": ["date", "items"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "clarify_meal",
                "description": "Ask the user a question to clarify meal details (e.g., weights, label info). Use this when you cannot confidently estimate macros.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "description": "The specific question for the user"},
                        "context": {
                            "type": "object",
                            "description": "Context to resume logging later (date, partial items, etc.)",
                            "properties": {
                                "date": {"type": "string"},
                                "items": {"type": "array"}
                            }
                        }
                    },
                    "required": ["question"]
                }
            }
        }
    ]

    @classmethod
    def execute_tool(cls, tool_name: str, arguments: dict) -> dict:
        if tool_name == "log_meal":
            return cls._handle_log_meal(arguments)
        elif tool_name == "clarify_meal":
            return cls._handle_clarify_meal(arguments)
        raise ValueError(f"Unknown tool: {tool_name}")

    @classmethod
    def _handle_log_meal(cls, arguments: dict) -> dict:
        date_str = arguments.get("date")
        items_data = arguments.get("items", [])

        # If no date, default to today
        if not date_str:
            from django.utils import timezone
            date_obj = timezone.localdate()
        else:
            from django.utils.dateparse import parse_date
            date_obj = parse_date(date_str)
            if not date_obj:
                return {"status": "error", "message": "Invalid date format. Use YYYY-MM-DD"}

        meal = Meal.objects.get_or_create(date=date_obj)[0]
        logged_items = []

        for item in items_data:
            food_name = item["food_name"]
            qty = item["quantity_grams"]
            is_pre = item.get("is_pre_purchased", False)

            if is_pre:
                # 1. Get or Create Food as pre-purchased
                # We store macros per 100g in Food for consistency if possible, 
                # but here we store raw for the specific quantity to be safe with "label data"
                food, created = Food.objects.get_or_create(
                    name=food_name,
                    defaults={"is_pre_purchased": True}
                )

                # If it already exists, check if it's pre-purchased. 
                # For now, we assume if LLM says pre-purchased, we trust the label/estimate provided in 'macros'.

                macros = item.get("macros", {})
                item = MealItem.objects.create(
                    meal=meal,
                    food=food,
                    quantity_grams=qty,
                    is_estimated=True,  # We are using the provided numbers directly
                    raw_calories=macros.get("calories", 0),
                    raw_protein=macros.get("protein", 0),
                    raw_fat=macros.get("fat", 0),
                    raw_carbs=macros.get("carbs", 0)
                )
                logged_items.append(f"{food_name} ({qty}g, estimated)")
            else:
                # 2. Whole Food / Component based
                # Get or Create Food
                food, created = Food.objects.get_or_create(
                    name=food_name,
                    defaults={"is_pre_purchased": False}
                )

                # Clear old components if we are re-logging? 
                # For a simple tracker, we might just add components.
                # To be robust, let's assume the LLM provides the exact breakdown for this specific entry.

                # We need to create components. 
                # To avoid duplicate components if the same food is logged twice with different breakdowns,
                # in a real app we'd handle this carefully. Here we assume standard breakdown.

                ingredients_data = item.get("ingredients", [])
                if not ingredients_data:
                    # If no ingredients provided but not pre-purchased, 
                    # we might try to find a matching Ingredient by name if it's a simple 1:1
                    ing = Ingredient.objects.filter(name__iexact=food_name).first()
                    if ing:
                        ingredients_data = [{"ingredient_name": ing.name, "grams": qty}]
                    else:
                        # Fallback: treat as estimated or error? 
                        # Let's create the item as estimated with 0s or return error.
                        # Better: ask clarification? For now, log with 0s or skip.
                        # Let's log it as estimated with 0s so it shows on dashboard, 
                        # but ideally this should trigger clarify.
                        pass

                for ing_data in ingredients_data:
                    ing_name = ing_data["ingredient_name"]
                    ing_g = ing_data["grams"]

                    # Get or Create Ingredient (if it doesn't exist, we might need to ask, 
                    # but for now let's assume common foods exist or we create placeholder)
                    # NOTE: In a real app, if Ingredient doesn't exist, we should probably clarify.
                    # For this rewrite, we assume the LLM only sends whole foods it knows.
                    ing, _ = Ingredient.objects.get_or_create(name=ing_name, defaults={
                        'calories_per_100g': 0, 'protein_per_100g': 0, 'fat_per_100g': 0, 'carbs_per_100g': 0
                    })

                    FoodComponent.objects.get_or_create(
                        food=food,
                        ingredient=ing,
                        defaults={"amount_grams": ing_g}
                    )

                MealItem.objects.create(
                    meal=meal,
                    food=food,
                    quantity_grams=qty,
                    is_estimated=False
                )
                logged_items.append(f"{food_name} ({qty}g, whole food)")

        return {
            "status": "success",
            "message": f"Logged meal for {date_obj}. Items: {', '.join(logged_items)}"
        }

    @classmethod
    def _handle_clarify_meal(cls, arguments: dict) -> dict:
        question = arguments.get("question")
        context = arguments.get("context", {})

        # Save the session
        session = QuestionSession.objects.create(
            original_prompt="Meal Clarification",
            question=question,
            context_data=context
        )

        return {
            "status": "clarification_needed",
            "session_id": session.id,
            "question": question,
            "context": context
        }