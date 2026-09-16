class DirectMFPClient:
    """Deprecated compatibility shim for the removed local-only logger."""

    def __init__(self, username=None, password=None):
        self.username = username

    def log_meal(
        self,
        food_name,
        calories,
        protein_g,
        carbs_g,
        fat_g,
        diary_date,
        meal_name,
    ):
        raise RuntimeError(
            "Unverified local logger is disabled; use cli.py for verified live writes"
        )
