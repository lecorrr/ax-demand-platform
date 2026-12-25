"""The demand forecast, one to 52 weeks ahead per store and item.

It reads the published dataset and nothing else. A planner's rule makes the forecast, and a model
corrects the weeks with a promotion planned, where the rule is far too low.
"""
