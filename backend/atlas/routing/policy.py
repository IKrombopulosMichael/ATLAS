"""ATLAS routing policy — dynamic, explainable model selection.

Everything here is data-driven. Candidate identity comes from the `models`
table; user tuning comes from the `settings` row keyed "routing". No model or
provider names appear in this module (enforced by tests/test_routing_no_hardcoding.py).

Deterministic scoring (documented in RouteDecision.reason):
    score = weights.health        * health_value(status)
          + weights.latency       * latency_value(ema)
          + weights.context       * headroom_value(context_length, context_estimate)
          + weights.failure       * failure_value(failure_count)
          + weights.recency       * recency_value(last_seen_at, vs. other candidates)
          + weights.provider_pref * preference_value(req/settings preferred providers)
          + weights.task_affinity * affinity_value(task_type, settings)
          + weights.reasoning     * (needs_reasoning and supports_reasoning)

escalate() uses the same score but breaks near-ties toward larger
context_length, then healthier status — a handoff to a stronger model.
"""
from __future__ import annotations

from datetime import datetime, timezone
from functools import cmp_to_key
from typing import Any

from atlas.contracts import RouteDecision, RouteRequest, now_iso
from atlas.core.config import Settings
from atlas.core.db import Database, from_json, to_json

SETTINGS_KEY = "routing"

# -- tunables ----------------------------------------------------------------
# Overridable via the 'routing' settings row, key "weights".
DEFAULT_WEIGHTS: dict[str, float] = {
    "health": 30.0,
    "latency": 20.0,
    "context_headroom": 15.0,
    "failure": 15.0,
    "recency": 10.0,
    "provider_preference": 5.0,
    # A user pin is an explicit instruction: it outranks weak signals
    # (recency, unknown-health) but never overrides a hard filter like down.
    "model_preference": 20.0,
    "task_affinity": 5.0,
    "reasoning": 0.0,
}

# Context must exceed the estimate by this margin (hard filter).
CONTEXT_SAFETY = 1.25
# Context/estimate ratio that earns a full headroom score.
CONTEXT_HEADROOM_FULL = 2.0
# Latency EMA (ms) reference for the latency curve.
LATENCY_SCALE_MS = 1000.0
# Factor value used when a data point is missing (NULL latency/context etc.).
NEUTRAL_FACTOR = 0.5
# Consecutive failures before a model leaves rotation.
FAILURE_THRESHOLD = 3
# EMA smoothing factor for latency updates (new = 0.7*old + 0.3*observed).
EMA_NEW_SHARE = 0.3
# Alternatives reported alongside the pick.
MAX_ALTERNATIVES = 3
# Scores closer than this count as tied (escalation tie-break).
TIE_EPSILON = 1e-9

_HEALTH_VALUE = {"healthy": 1.0, "degraded": 0.5, "unknown": 0.25}


class RoutingError(RuntimeError):
    """No eligible model for a request. Never fabricate a pick."""


# -- small deterministic helpers --------------------------------------------

def _as_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _health_value(status: Any) -> float:
    return _HEALTH_VALUE.get(str(status or "").strip().lower(), _HEALTH_VALUE["unknown"])


def _latency_value(latency_ema: Any) -> float:
    ema = _as_float(latency_ema)
    if ema is None:
        return NEUTRAL_FACTOR                 # unknown latency -> neutral
    if ema <= 0:
        return 1.0
    return 1.0 / (1.0 + ema / LATENCY_SCALE_MS)


def _context_value(context_length: Any, context_estimate: int) -> float:
    length = None if context_length is None else _as_float(context_length)
    if length is None or length < 0:
        return NEUTRAL_FACTOR                 # NULL length passes with penalty
    if context_estimate <= 0:
        return 1.0
    ratio = length / float(max(context_estimate, 1))
    return _clamp(ratio / CONTEXT_HEADROOM_FULL)


def _failure_value(failure_count: Any) -> float:
    return 1.0 / (1.0 + max(0, int(failure_count or 0)))


def _parse_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _recency_values(rows: list[dict]) -> dict[str, float]:
    """Newest candidate -> 1.0, oldest -> 0.0; missing/only-one -> neutral."""
    stamps = {row["id"]: _parse_timestamp(row.get("last_seen_at")) for row in rows}
    known = [t for t in stamps.values() if t is not None]
    if len(known) < 2:
        return {row["id"]: NEUTRAL_FACTOR for row in rows}
    low, high = min(known), max(known)
    span = high - low
    out: dict[str, float] = {}
    for row in rows:
        stamp = stamps[row["id"]]
        out[row["id"]] = NEUTRAL_FACTOR if stamp is None or span <= 0 else (stamp - low) / span
    return out


def _provider_preference(provider: str, req: RouteRequest, prefs: dict) -> float:
    value = 0.0
    if req.preferred_provider and provider == req.preferred_provider:
        value += 0.5
    listed = prefs.get("preferred_providers")
    if isinstance(listed, (list, tuple)) and provider in listed:
        index = list(listed).index(provider)
        value += 1.0 - (index / len(listed))   # earlier entries weighed more
    return _clamp(value)


def _model_preference(model_id: str, req: RouteRequest, prefs: dict) -> float:
    """User-pinned models: settings list first, then the request's own list."""
    value = 0.0
    listed = prefs.get("preferred_models")
    if isinstance(listed, (list, tuple)):
        for index, pinned in enumerate(listed):
            if pinned == model_id:
                value = max(value, 1.0 - (index / max(len(listed), 1)))
                break
    for index, pinned in enumerate(req.preferred_models or []):
        if pinned == model_id:
            value = max(value, 1.0 - (index / max(len(req.preferred_models), 1)))
            break
    return _clamp(value)


def _task_affinity(task_type: str, prefs: dict) -> float:
    affinities = prefs.get("task_affinities")
    if not isinstance(affinities, dict):
        return 0.0
    return _clamp(_as_float(affinities.get(task_type)) or 0.0)


def _merged_weights(prefs: dict) -> dict[str, float]:
    weights = dict(DEFAULT_WEIGHTS)
    raw = prefs.get("weights")
    if isinstance(raw, dict):
        for key, value in raw.items():
            number = _as_float(value)
            if key in weights and number is not None and number >= 0:
                weights[key] = number
    return weights


def _exclusion_reason(row_id: str, excluded: set[str]) -> str | None:
    return "excluded" if row_id in excluded else None


def _filter_failure(row: dict, req: RouteRequest) -> str | None:
    """Hard filters. Returns a human-readable reason, or None if eligible."""
    if str(row.get("status") or "").strip().lower() == "down":
        return "status=down"
    if req.needs_tools and not row.get("supports_tools"):
        return "needs_tools but supports_tools=0"
    if req.needs_vision and not row.get("supports_vision"):
        return "needs_vision but supports_vision=0"
    extra = from_json(row.get("extra"), {})
    if isinstance(extra, dict) and extra.get("chat_capable") is False:
        # Non-conversational family (guard/guardrail, embeddings, rerank, ASR/TTS,
        # detectors, ...) — never routed for conversational work.
        return "chat_capable=false"
    if req.context_estimate > 0 and row.get("context_length") is not None:
        length = _as_float(row.get("context_length"))
        required = req.context_estimate * CONTEXT_SAFETY
        if length is not None and length < required:
            return f"context_length {int(length)} < required {int(required)}"
    return None


def _default_comparator(a: dict, b: dict) -> int:
    diff = a["score"] - b["score"]
    if abs(diff) > TIE_EPSILON:
        return -1 if diff > 0 else 1
    return (a["model"] > b["model"]) - (a["model"] < b["model"])


def _escalation_comparator(a: dict, b: dict) -> int:
    """Tie-break toward larger context_length, then healthier status."""
    diff = a["score"] - b["score"]
    if abs(diff) > TIE_EPSILON:
        return -1 if diff > 0 else 1
    len_a = a["context_length"] if isinstance(a["context_length"], int) else -1
    len_b = b["context_length"] if isinstance(b["context_length"], int) else -1
    if len_a != len_b:
        return -1 if len_a > len_b else 1
    health_a, health_b = _health_value(a["status"]), _health_value(b["status"])
    if health_a != health_b:
        return -1 if health_a > health_b else 1
    return (a["model"] > b["model"]) - (a["model"] < b["model"])


class RoutingEngine:
    """Picks a model for each unit of work from the registry + health data."""

    def __init__(self, db: Database, providers: Any, settings: Settings) -> None:
        self.db = db
        self.providers = providers
        self.settings = settings

    # -- public API ----------------------------------------------------------

    async def route(self, req: RouteRequest) -> RouteDecision:
        """Score candidates from `models`; return the pick + a documented reason."""
        ranking, total = await self._rank(req, set(req.exclude or []), escalate_mode=False)
        if not ranking:
            raise RoutingError(
                f"no eligible model: task_type={req.task_type} "
                f"needs_tools={req.needs_tools} needs_vision={req.needs_vision} "
                f"context_estimate={req.context_estimate} "
                f"exclude={list(req.exclude or [])} candidates={total}"
            )
        best = ranking[0]
        reason = self._decision_reason("default", req, best, ranking, total)
        return RouteDecision(
            model=best["model"],
            provider=best["provider"],
            reason=reason,
            policy="default",
            alternatives=[entry["model"] for entry in ranking[1 : 1 + MAX_ALTERNATIVES]],
        )

    async def explain(self, req: RouteRequest) -> list[dict]:
        """Full scoring breakdown for the API: [{model, score, factors}]."""
        ranking, _total = await self._rank(req, set(req.exclude or []), escalate_mode=False)
        return [
            {
                "model": entry["model"],
                "score": round(entry["score"], 4),
                "factors": {k: round(v, 4) for k, v in entry["factors"].items()},
            }
            for entry in ranking
        ]

    async def report_failure(self, model_id: str, error: str) -> None:
        """Count failures; 3 consecutive -> status=down; record last error."""
        row = await self._fetch_model(model_id)
        count = int(row.get("failure_count") or 0) + 1
        extra = from_json(row.get("extra"), {})
        if not isinstance(extra, dict):
            extra = {}
        extra["last_error"] = error
        extra["last_failure_at"] = now_iso()
        status = "down" if count >= FAILURE_THRESHOLD else row.get("status")
        await self.db.execute(
            "UPDATE models SET failure_count = ?, extra = ?, status = ? WHERE id = ?",
            [count, to_json(extra), status, model_id],
        )

    async def report_success(self, model_id: str, latency_ms: float) -> None:
        """Update latency EMA (NULL-safe); reset failures; un-degrade."""
        row = await self._fetch_model(model_id)
        observed = _as_float(latency_ms)
        old = _as_float(row.get("latency_ms_ema"))
        if observed is None:
            ema = old
        elif old is None:
            ema = observed
        else:
            ema = round((1.0 - EMA_NEW_SHARE) * old + EMA_NEW_SHARE * observed, 2)
        status = row.get("status")
        if str(status or "").strip().lower() == "degraded":
            status = "healthy"
        seen_at = now_iso()
        await self.db.execute(
            "UPDATE models SET failure_count = 0, latency_ms_ema = ?, "
            "status = ?, last_seen_at = ? WHERE id = ?",
            [ema, status, seen_at, model_id],
        )

    async def escalate(self, req: RouteRequest, current_model: str, reason: str) -> RouteDecision:
        """Handoff: pick a stronger model, excluding the current one."""
        excluded = set(req.exclude or []) | {current_model}
        ranking, total = await self._rank(req, excluded, escalate_mode=True)
        if not ranking:
            provider = ""
            try:
                row = await self._fetch_model(current_model)
                provider = row.get("provider") or ""
            except RoutingError:
                provider = current_model.split("/", 1)[0]
            text = (
                f"escalation from {current_model} ({reason}) found no eligible "
                f"alternative after excluding it (candidates={total}); staying on "
                f"{current_model}"
            )
            return RouteDecision(
                model=current_model,
                provider=provider,
                reason=text,
                policy="escalation",
                alternatives=[],
            )
        best = ranking[0]
        text = f"escalation from {current_model} ({reason}); " + self._decision_reason(
            "escalation", req, best, ranking, total
        )
        return RouteDecision(
            model=best["model"],
            provider=best["provider"],
            reason=text,
            policy="escalation",
            alternatives=[entry["model"] for entry in ranking[1 : 1 + MAX_ALTERNATIVES]],
        )

    # -- internals -----------------------------------------------------------

    async def _rank(self, req: RouteRequest, excluded: set[str], escalate_mode: bool):
        """Return (ranked eligible entries, total candidate count)."""
        rows = await self._load_candidates()
        eligible: list[dict] = []
        for row in rows:
            why = _exclusion_reason(row.get("id") or "", excluded) or _filter_failure(row, req)
            if why is None:
                eligible.append(row)
        if not eligible:
            return [], len(rows)
        prefs = await self._load_prefs()
        weights = _merged_weights(prefs)
        recency = _recency_values(eligible)
        scored = []
        for row in eligible:
            factors = self._factors(row, req, weights, prefs, recency[row["id"]])
            scored.append(
                {
                    "model": row["id"],
                    "provider": row.get("provider"),
                    "score": sum(factors.values()),
                    "factors": factors,
                    "context_length": row.get("context_length"),
                    "status": row.get("status"),
                }
            )
        comparator = _escalation_comparator if escalate_mode else _default_comparator
        scored.sort(key=cmp_to_key(comparator))
        return scored, len(rows)

    def _factors(
        self,
        row: dict,
        req: RouteRequest,
        weights: dict[str, float],
        prefs: dict,
        recency_value: float,
    ) -> dict[str, float]:
        factors = {
            "health": weights["health"] * _health_value(row.get("status")),
            "latency": weights["latency"] * _latency_value(row.get("latency_ms_ema")),
            "context_headroom": weights["context_headroom"]
            * _context_value(row.get("context_length"), req.context_estimate),
            "failure": weights["failure"] * _failure_value(row.get("failure_count")),
            "recency": weights["recency"] * recency_value,
            "provider_preference": weights["provider_preference"]
            * _provider_preference(row.get("provider") or "", req, prefs),
            "model_preference": weights["model_preference"]
            * _model_preference(row.get("id") or "", req, prefs),
            "task_affinity": weights["task_affinity"] * _task_affinity(req.task_type, prefs),
            "reasoning": weights["reasoning"]
            * (1.0 if (req.needs_reasoning and row.get("supports_reasoning")) else 0.0),
        }
        return factors

    def _decision_reason(
        self, policy: str, req: RouteRequest, best: dict, ranking: list[dict], total: int
    ) -> str:
        parts = ", ".join(f"{key}={value:.2f}" for key, value in best["factors"].items())
        text = (
            f"{best['model']} selected over {len(ranking) - 1} other eligible model(s) "
            f"of {total} candidate(s); policy={policy} task_type={req.task_type} "
            f"complexity={req.complexity}; score={best['score']:.3f}; "
            f"factors: {parts}"
        )
        if req.context_estimate > 0:
            if best["context_length"] is None:
                text += (
                    f"; context_length NULL passed with penalty "
                    f"(needed >{int(req.context_estimate * CONTEXT_SAFETY)})"
                )
            else:
                text += (
                    f"; context {int(best['context_length'])} >= required "
                    f"{int(req.context_estimate * CONTEXT_SAFETY)}"
                )
        return text

    async def _load_candidates(self) -> list[dict]:
        return await self.db.fetch_all("SELECT * FROM models")

    async def _fetch_model(self, model_id: str) -> dict:
        row = await self.db.fetch_one("SELECT * FROM models WHERE id = ?", [model_id])
        if row is None:
            raise RoutingError(f"model not in registry: {model_id}")
        return row

    async def _load_prefs(self) -> dict:
        row = await self.db.fetch_one(
            "SELECT value FROM settings WHERE key = ?", [SETTINGS_KEY]
        )
        if not row:
            return {}
        data = from_json(row.get("value"), {})
        return data if isinstance(data, dict) else {}


async def build_router(db: Database, providers: Any, settings: Settings) -> RoutingEngine:
    """Factory used by the API/agent seams."""
    return RoutingEngine(db, providers, settings)