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
            join = config.get("join_fields", {})
            if join:
                values = {facts[k]["attributes"].get(join.get(facts[k]["source"])) for k in refs}
                if None in values or len(values) != 1:
                    continue
            if {facts[key]["source"] for key in refs} == set(signals):
                hypotheses.setdefault(f"{service}/{cause}", sorted(refs))
    return hypotheses


def reconcile(config, facts, opinions):
    rules = attribute(config, facts)
    confirmed = dict(rules)
    for opinion in opinions:
        for cause in list(confirmed):
            refs = opinion.get(cause, [])
            service, fault = cause.split("/", 1)
            # Only a configured fault-specific signal can anchor independent corroboration.
            anchors = config.get("anchors", {}).get(fault, [])
            if (not isinstance(refs, list) or not refs or not all(
                    isinstance(k, str) and k in facts and facts[k]["service"] == service for k in refs)):
                del confirmed[cause]
                continue
            common = set(refs).intersection(rules[cause])
            if (not any(facts[k]["source"] in anchors for k in common)
                    and {facts[k]["source"] for k in common} != {facts[k]["source"] for k in rules[cause]}):
                del confirmed[cause]
    return {"rules": rules, "opinions": opinions, "confirmed": confirmed,
            "status": "supported" if confirmed else "abstain"}
