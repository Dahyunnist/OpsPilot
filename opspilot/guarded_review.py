"""Opt-in injection boundary. No automatic credential or provider discovery."""
from threading import Lock
from .evidence import digest


class GuardedReview:
    """All experts must share this instance. Costs in integer nanodollars.

    The trusted factory pins model/endpoint, disables retry and enforces timeout.
    Count must include model-specific template overhead. The allowlist is supplied
    by the operator, never derived from a model response.
    """
    def __init__(self, factory, *, model, approved, count, cap, input_price,
                 output_price, max_calls, input_limit, allow=False):
        for n in (cap,input_price,output_price,max_calls,input_limit):
            if type(n) is not int or n <= 0:
                raise ValueError("positive integer limits required")
        if not model or max_calls > 8 or input_limit > 8192:
            raise ValueError("limits")
        self.factory, self.model, self.count = factory, model, count
        self.approved = frozenset(approved)
        self.allow = allow is True
        self.cap, self.input_limit = cap, input_limit
        self.rates = input_price, output_price
        self.remaining = max_calls
        self.reserved = self.used = 0
        self.stopped = False
        self.lock = Lock()
        self.provider = None

    def complete(self, system, user, token_budget):
        with self.lock:
            if (not self.allow or self.stopped or not self.remaining
                    or type(token_budget) is not int or not 1 <= token_budget <= 512
                    or digest([self.model,system,user,token_budget]) not in self.approved):
                raise PermissionError("unapproved")
            size = self.count(system,user)
            if type(size) is not int or not 0 < size <= self.input_limit:
                raise ValueError("input limit")
            a,b = self.rates
            reserve = self.input_limit*a + token_budget*b
            if self.reserved + reserve > self.cap:
                raise RuntimeError("reserve limit")
            self.remaining -= 1
            self.reserved += reserve
            self.stopped = True
            if self.provider is None:
                self.provider = self.factory()
            if self.provider.model != self.model:
                raise PermissionError("model mismatch")
            reply = self.provider.complete(system,user,token_budget)
            usage = reply.get("usage",{})
            x,y = usage.get("prompt_tokens"),usage.get("completion_tokens")
            if (type(x) is not int or type(y) is not int or not 0 < x <= self.input_limit
                    or not 0 < y <= token_budget):
                raise ValueError("unknown usage")
            self.used += x*a + y*b
            self.stopped = False
            return reply
