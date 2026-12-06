class Stopped(Exception):
    """Controlled terminal outcome, distinct from an interrupted run."""


class ToolError(Exception):
    def __init__(self, error_type):
        self.error_type = error_type
        super().__init__(error_type)
