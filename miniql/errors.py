"""Exception types raised by MiniQL."""


class MiniQLError(Exception):
    """Base class for every error MiniQL raises on purpose."""


class SQLSyntaxError(MiniQLError):
    """The SQL text could not be tokenized or parsed.

    When the original SQL and a character offset are known, the message
    includes the offending line with a caret under the error position.
    """

    def __init__(self, message, sql=None, pos=None):
        self.message = message
        self.sql = sql
        self.pos = pos
        super().__init__(self._format())

    def _format(self):
        if self.sql is None or self.pos is None:
            return self.message
        line_start = self.sql.rfind("\n", 0, self.pos) + 1
        line_end = self.sql.find("\n", self.pos)
        if line_end == -1:
            line_end = len(self.sql)
        line = self.sql[line_start:line_end]
        caret = " " * (self.pos - line_start) + "^"
        return f"{self.message} (at position {self.pos})\n  {line}\n  {caret}"


class PlanError(MiniQLError):
    """The query parsed but cannot be turned into a valid plan
    (unknown table or column, misuse of aggregates, ...)."""


class ExecutionError(MiniQLError):
    """Something went wrong while running a plan."""
