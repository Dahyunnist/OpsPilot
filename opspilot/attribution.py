import math


def matches(attrs, signal):
    if any(attrs.get(k) != v for k, v in signal.get("match", {}).items()):
        return False
    value = attrs.get(signal["field"])
    if signal["op"] == "eq":
        return value == signal["value"]
    try:
        return not isinstance(value, bool) and math.isfinite(float(value)) and float(value) >= signal["value"]
    except (ValueError, TypeError, OverflowError):
        return False


def attribute(config, facts):
    hypotheses = {}
    for cause, signals in [*config["faults"].items(), *config.get("alternatives", {}).items()]:
        for service in config["topology"]:
            refs = [key for key, row in facts.items() if row["service"] == service
                    and row["source"] in signals
                    and matches(row["attributes"], signals[row["source"]])]
            if {facts[key]["source"] for key in refs} == set(signals):
                hypotheses.setdefault(f"{service}/{cause}", sorted(refs))
    return hypotheses


def reconcile(config, facts, opinions):
    rules = attribute(config, facts)
    confirmed = dict(rules)
    for opinion in opinions:
        for cause in list(confirmed):
            refs = opinion.get(cause, [])
            if (not isinstance(refs, list) or not all(isinstance(k, str) and k in rules[cause] for k in refs)
                    or {facts[k]["source"] for k in refs} != {facts[k]["source"] for k in rules[cause]}):
                del confirmed[cause]
    return {"rules": rules, "opinions": opinions, "confirmed": confirmed,
            "status": "supported" if confirmed else "abstain"}
