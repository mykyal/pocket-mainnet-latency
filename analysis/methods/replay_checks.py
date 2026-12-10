"""Compare recomputed records with frozen results across numerical builds."""

REPLAY_ABS_TOL = 1e-8


def is_best_oob_choice(k, scores):
    """Check the one-based out-of-bag model count against the best score."""
    return (
        type(k) is int
        and isinstance(scores, list)
        and 1 <= k <= len(scores)
        and scores[k - 1] - min(scores) <= REPLAY_ABS_TOL
    )


def compare_replay(computed, retained, path):
    """Verify matching records and report the largest numeric gap and tied choices."""
    max_delta = 0.0
    oob_ties = 0

    def compare(actual, expected, field):
        nonlocal max_delta, oob_ties

        if type(actual) is not type(expected):
            raise ValueError(
                f"{field}: recomputed type {type(actual).__name__}, "
                f"retained type {type(expected).__name__}"
            )
        if isinstance(actual, dict):
            if actual.keys() != expected.keys():
                raise ValueError(f"{field}: record keys differ")
            for key in actual:
                if key == "oob_k" and actual[key] != expected[key]:
                    selections = (actual[key], expected[key])
                    score_vectors = (actual.get("oob_mae"), expected.get("oob_mae"))
                    if all(is_best_oob_choice(k, scores) for k in selections for scores in score_vectors):
                        oob_ties += 1
                        continue
                compare(actual[key], expected[key], f"{field}.{key}")
        elif isinstance(actual, list):
            if len(actual) != len(expected):
                raise ValueError(f"{field}: record lengths {len(actual)} and {len(expected)} differ")
            for index, (value, reference) in enumerate(zip(actual, expected)):
                compare(value, reference, f"{field}[{index}]")
        elif isinstance(actual, float):
            delta = abs(actual - expected)
            if not delta <= REPLAY_ABS_TOL:
                raise ValueError(
                    f"{field}: recomputed {actual!r}, retained {expected!r}, "
                    f"absolute difference {delta:.3g} exceeds {REPLAY_ABS_TOL:.0e}"
                )
            max_delta = max(max_delta, delta)
        elif actual != expected:
            raise ValueError(f"{field}: recomputed {actual!r}, retained {expected!r}")

    compare(computed, retained, path)
    return max_delta, oob_ties
