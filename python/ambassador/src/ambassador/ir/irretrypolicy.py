import re
from typing import TYPE_CHECKING

from ..config import Config
from .irresource import IRResource

if TYPE_CHECKING:
    from .ir import IR  # pragma: no cover

# Envoy wants durations in the protobuf JSON encoding: a decimal number of seconds with an "s"
# suffix, e.g. "0.025s" for 25 milliseconds.
DurationRE = re.compile(r"^[0-9]+(\.[0-9]{1,9})?s$")


class IRRetryPolicy(IRResource):
    def __init__(
        self,
        ir: "IR",
        aconf: Config,
        rkey: str = "ir.retrypolicy",
        kind: str = "IRRetryPolicy",
        name: str = "ir.retrypolicy",
        **kwargs,
    ) -> None:
        # print("IRRetryPolicy __init__ (%s %s %s)" % (kind, name, kwargs))

        super().__init__(ir=ir, aconf=aconf, rkey=rkey, kind=kind, name=name, **kwargs)

    def setup(self, ir: "IR", aconf: Config) -> bool:
        if not self.validate_retry_policy():
            self.post_error("Invalid retry policy specified: {}".format(self))
            return False

        per_try_timeout = self.get("per_try_timeout", None)

        if (per_try_timeout is not None) and not (
            isinstance(per_try_timeout, str) and DurationRE.match(per_try_timeout)
        ):
            self.post_error(
                'Invalid retry policy: per_try_timeout "{}" must be a number of seconds, '
                'e.g. "5s" or "0.025s"'.format(per_try_timeout)
            )
            return False

        return True

    def validate_retry_policy(self) -> bool:
        retry_on = self.get("retry_on", None)

        is_valid = False
        if retry_on in {
            "5xx",
            "gateway-error",
            "connect-failure",
            "retriable-4xx",
            "refused-stream",
            "retriable-status-codes",
        }:
            is_valid = True

        return is_valid

    def as_dict(self) -> dict:
        raw_dict = super().as_dict()

        for key in list(raw_dict):
            if key in [
                "_active",
                "_errored",
                "_referenced_by",
                "_rkey",
                "kind",
                "location",
                "name",
                "namespace",
                "metadata_labels",
            ]:
                raw_dict.pop(key, None)

        return raw_dict
