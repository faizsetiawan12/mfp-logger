class WindowsChromeCDPBridge:
    """Deprecated compatibility shim.

    Live writes must use ``mfp_logger.cdp_direct`` because that path performs an
    authenticated write plus exact diary read-back verification.
    """

    def __init__(self, port=9222):
        self.port = port

    def log_meal_via_browser(
        self,
        food_name: str,
        calories: float,
        protein: float,
        carbs: float,
        fat: float,
        date_str: str,
        meal_name: str,
    ):
        raise RuntimeError(
            "Unverified compatibility logger is disabled; use cli.py for verified live writes"
        )
