"""One process-wide admission limit for actual model requests and their streams."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from time import monotonic
from typing import Any

from src.core.research_run import (
    ResearchStopped,
    current_research,
    parent_cancel_check,
    research_dimension,
)
from src.llm.attempt import (
    ENTRY_AGENT,
    ENTRY_ANALYSIS,
    ENTRY_CHANNEL_TEST,
    ENTRY_SECTOR,
    ENTRY_MARKET_REVIEW,
    ENTRY_SCREEN_RERANK,
    ENTRY_VISION,
    STATUS_CANCELLED_IN_FLIGHT,
    STATUS_IN_FLIGHT,
    STATUS_OK,
    STATUS_PROVIDER_ERROR,
    attempt_collector,
    STATUS_QUEUE_TIMEOUT,
    STATUS_STOPPED_PRE_OUTBOUND,
    STATUS_TIMEOUT,
    STATUS_TRUNCATED,
    ModelAttempt,
    attempt_entry,
    attempt_stock_code,
    classify_call_error,
    current_attempt,
    last_attempt,
)

logger = logging.getLogger(__name__)
_init_lock = threading.Lock()
_slots: threading.BoundedSemaphore | None = None
_in_flight = 0
_admitted: ContextVar[bool] = ContextVar("model_request_admitted", default=False)


class ModelQueueTimeout(TimeoutError):
    """The caller's time budget expired while waiting for model capacity."""


def _get_slots() -> threading.BoundedSemaphore:
    global _slots
    with _init_lock:
        if _slots is None:
            from src.config import get_config

            _slots = threading.BoundedSemaphore(get_config().deep_research_llm_concurrency)
        return _slots


def _remaining(deadline: float | None) -> float | None:
    run = current_research.get()
    if run is not None:
        run.check()
    _parent_cancel()
    if deadline is None:
        return None
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ModelQueueTimeout("等待模型额度超时，尚未发送模型请求")
    return remaining


def _deadline(kwargs: dict[str, Any]) -> float | None:
    timeout = kwargs.get("timeout")
    deadline = monotonic() + timeout if isinstance(timeout, (int, float)) else None
    run = current_research.get()
    if run is not None:
        run.check()
        deadline = min(deadline, run.deadline) if deadline is not None else run.deadline
    # Nested outer deadline (e.g. the specialty's own min-deadline) also caps a
    # model request: it must not extend the outer cutoff with a longer timeout.
    from src.patches.eastmoney_patch import request_deadline

    outer = request_deadline.get()
    if outer is not None:
        deadline = min(deadline, outer) if deadline is not None else outer
    return deadline


def _parent_cancel() -> None:
    """Independent-specialty admission: honour the parent run's cancellation.

    The specialty clears ``current_research`` for source/retention isolation;
    this callback-only context keeps the parent cancellation effective at the
    same admission boundary without restoring deep-research eligibility.
    """
    check = parent_cancel_check.get()
    if check is not None:
        check()


def _request_stop() -> BaseException | None:
    """Request-level stop fact at the admission boundary (owning client gone).

    Reuses the native transport's stop probe: run-scoped cancellation is
    already enforced by ``_remaining`` (``run.check``); this adds the
    request-scoped probe so a closed request neither waits out the queue nor
    produces a fresh outbound once admitted. Checked on the bounded queue
    poll slice and again after the permit is granted, before any physical
    dispatch — no watcher thread is involved, and callers that never bind a
    probe (ordinary reports, channel tests) are unaffected.
    """
    from src.llm.native_transport import _current_run_stop

    return _current_run_stop()


class _LimitedStream(Iterator[Any]):
    """Own a permit until the underlying stream ends or is explicitly closed.

    The attempt stays in_flight while the stream is open: a returned-but-
    unconsumed stream is not a success. Natural exhaustion (StopIteration)
    finalizes ok; a read failure refines the failure terminal state; a usage
    chunk arriving in the stream tail is adopted.
    """

    def __init__(self, stream: Any, release: Callable[[], None], attempt: ModelAttempt | None = None, *, budget_phase: str = "response_total") -> None:
        self._stream = iter(stream)
        self._release = release
        self._attempt = attempt
        self._close_lock = threading.Lock()
        self._closed = False
        # The run that owned this stream at creation. Consumption may happen
        # after the caller's bind() scope exited, so cancellation and usage
        # attribution must use this captured reference, not a fresh lookup.
        from src.core.research_run import current_research

        self._run = current_research.get()
        self._budget_phase = budget_phase

    def __iter__(self) -> _LimitedStream:
        return self

    def __next__(self) -> Any:
        try:
            chunk = next(self._stream)
        except StopIteration:
            self._close_normally()
            raise
        except GeneratorExit:
            self.close()
            raise
        except BaseException as exc:
            # Classify before close(): close() itself finalizes an untouched
            # in_flight attempt as truncated, which would mask the read error.
            if self._attempt is not None and self._attempt.status == STATUS_IN_FLIGHT:
                # A request-scoped stop (stream_stop) is the same cancellation
                # fact as a run stop: both classify cancelled_in_flight so the
                # send-failure path (_fail_attempt) and stream consumption
                # agree. Partial-delivery errors carry no stream_stop flag and
                # keep their truncation semantics.
                stopped = bool(getattr(exc, "stream_stop", False)) or (
                    self._run is not None and bool(self._run.stop_reason)
                )
                self._attempt.status = (
                    STATUS_CANCELLED_IN_FLIGHT
                    if stopped
                    else classify_call_error(exc, stopped=False)
                )
                # The timeout window (e.g. response_total on a shared native
                # budget) rides on the structured transport error; keep it on
                # the attempt even when the status came out truncated.
                phase = getattr(exc, "timeout_phase", "")
                if phase and not self._attempt.timeout_phase:
                    self._attempt.timeout_phase = self._budget_phase if phase == "response_total" else phase
            self.close()
            raise
        return chunk

    def _close_normally(self) -> None:
        if self._attempt is not None and self._attempt.status == STATUS_IN_FLIGHT:
            finish = self._attempt.finish_reason
            saw_terminal = getattr(self._stream, "terminal_seen", True)
            # Priority: cancellation, then an explicit provider truncation
            # (finish_reason length/content_filter on a chunk), then a stream
            # that ended without any terminal frame (unterminated response —
            # not ok even with zero delivery), else ok.
            if self._run is not None and self._run.stop_reason:
                self._attempt.status = STATUS_CANCELLED_IN_FLIGHT
            elif finish in {"length", "content_filter"}:
                self._attempt.status = STATUS_TRUNCATED
                self._attempt.finish_reason = finish
            elif not saw_terminal:
                self._attempt.status = STATUS_TRUNCATED
            else:
                self._attempt.status = STATUS_OK
                if finish:
                    self._attempt.finish_reason = finish
        self.close()

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            # An explicit close without a natural finish means the output was
            # not fully consumed: not ok. Cancellation of the owning run wins
            # (captured reference, valid after the caller's scope exited);
            # truncation terminal states set earlier keep their priority.
            if self._attempt is not None and self._attempt.status == STATUS_IN_FLIGHT:
                self._attempt.status = STATUS_CANCELLED_IN_FLIGHT if self._run is not None and self._run.stop_reason else STATUS_TRUNCATED
            try:
                close = getattr(self._stream, "close", None)
                if close is not None:
                    close()
            finally:
                # The permit must be released even when the underlying close
                # raises; otherwise one broken stream blocks the process slot.
                self._closed = True
                self._release()
                # Per-physical-outbound audit at stream finality (natural
                # end, early close, read error): an eligible outbound attempt
                # still without a row — the provider never reported usage —
                # gets its unknown row here, after every raw usage adoption
                # has run. Already-persisted attempts and other entries are
                # no-ops.
                if self._attempt is not None:
                    if self._attempt.usage_presence == "unset":
                        adopt_raw_stream_usage(self._attempt, None, observed=self._attempt.status == STATUS_OK)
                    _persist_attempt_audit(self._attempt)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _start_request(slots: threading.BoundedSemaphore, kwargs: dict[str, Any], queued_at: float, attempt: ModelAttempt) -> Callable[[], None]:
    global _in_flight
    started = monotonic()
    with _init_lock:
        _in_flight += 1
        active = _in_flight
    run = current_research.get()
    identity = run.run_id if run is not None else ""
    dim = research_dimension.get()
    attempt.queue_seconds = started - queued_at
    # Commit when the call enters the transport: a cancelled run's
    # partial_ready snapshot already shows this attempt as in_flight. The
    # state is in_flight — admission started a send, which is neither success
    # nor proof of outbound; outbound is only set by transport evidence (the
    # SDK post-call hook or a returned response object).
    attempt.status = STATUS_IN_FLIGHT
    attempt.commit(run)
    if run is not None:
        run.emit({"type": "model_start", "queue_seconds": started - queued_at})
    messages = kwargs.get("messages") or []
    input_chars = sum(len(str(message.get("content") or "")) for message in messages if isinstance(message, dict))
    logger.info("[ModelRequest] start run=%s dim=%s active=%d queue_seconds=%.3f input_chars=%d model=%s", identity, dim, active, started - queued_at, input_chars, kwargs.get("model"))

    def release() -> None:
        global _in_flight
        with _init_lock:
            _in_flight -= 1
            active = _in_flight
        slots.release()
        attempt.exec_seconds = monotonic() - started
        attempt.commit(run)
        if run is not None:
            run.emit({"type": "model_done", "model_seconds": monotonic() - started, "dim": dim})
        logger.info("[ModelRequest] end run=%s dim=%s active=%d model_seconds=%.3f model=%s", identity, dim, active, monotonic() - started, kwargs.get("model"))

    return release


def _new_attempt(kwargs: dict[str, Any]) -> ModelAttempt:
    run = current_research.get()
    entry, purpose = attempt_entry.get()
    # Message fingerprints are captured for the entries whose per-attempt
    # audit rows replace (ordinary report, #183) or join (market review,
    # #194) legacy winner rows: the rows must keep the same metadata the
    # legacy winner row carried. Chat summaries retain their previous HMACs.
    # Other entries' rows never carried
    # fingerprints, so admission there stays free of extra hashing/key IO.
    hmac_fields: dict[str, Any] = {}
    if entry in (ENTRY_ANALYSIS, ENTRY_MARKET_REVIEW) or (entry == ENTRY_AGENT and purpose == "chat_summary"):
        messages = kwargs.get("messages")
        if isinstance(messages, list):
            from src.llm.usage import build_message_hmacs

            hmac_fields = build_message_hmacs(messages)
    return ModelAttempt(
        run_id=run.run_id if run is not None else "",
        entry=entry,
        purpose=purpose,
        dim=research_dimension.get(),
        target_model=str(kwargs.get("model") or ""),
        stock_code=attempt_stock_code.get(),
        usage_hmac_fields=hmac_fields,
    )


def _extract_error_response_usage(attempt: ModelAttempt, error: BaseException) -> None:
    """Keep usage the provider returned on an error HTTP response.

    Observer coverage ends where litellm raises instead of returning; an
    APIStatusError still carries the raw httpx response, whose body may
    report real usage (e.g. a 429 with usage). Only the usage sub-object is
    read; nothing else from the body is stored.
    """
    if attempt.usage_presence != "unset":
        return
    from src.llm.usage import sanitized_provider_usage

    # Documented exception attributes first: APIStatusError.body already holds
    # the parsed error response (usage included on 4xx); the raw httpx
    # response is a fallback when the body attribute was not populated.
    body: Any = getattr(error, "body", None)
    if not isinstance(body, dict):
        response = getattr(error, "response", None)
        try:
            body = response.json() if response is not None else None
        except Exception:  # noqa: BLE001 - consumed/non-JSON bodies are absent
            body = None
    if isinstance(body, dict):
        usage = body.get("usage")
        if isinstance(usage, dict):
            attempt.usage_presence = "provided"
            attempt.usage_provided = sanitized_provider_usage(usage)
        elif "usage" in body:
            attempt.usage_presence = "absent"
    # An error response (any HTTP status) is transport evidence regardless of
    # whether its body parsed.
    attempt.outbound = True
    attempt.transport_observed = True


def _fail_attempt(attempt: ModelAttempt, error: BaseException, queued_at: float) -> None:
    """Record a terminal state for an attempt that never produced a response."""
    run = current_research.get()
    if attempt.outbound:
        _extract_error_response_usage(attempt, error)
    if isinstance(error, ModelQueueTimeout):
        status = STATUS_QUEUE_TIMEOUT
    elif isinstance(error, ResearchStopped) or getattr(error, "stream_stop", False):
        # One stop classification for run-scoped and request-scoped stops:
        # pre-outbound leaves nothing on the wire; after the outbound fact
        # the owning party ended this attempt — cancelled_in_flight
        # regardless of whether a research run backs the stop.
        status = (
            STATUS_STOPPED_PRE_OUTBOUND
            if not attempt.outbound
            else classify_call_error(error, stopped=True)
        )
    elif attempt.outbound:
        # Physical bytes already left the process: a run stop arriving after
        # the outbound fact is an in-flight cancellation, never pre-outbound.
        status = STATUS_CANCELLED_IN_FLIGHT if run is not None and run.stop_reason else classify_call_error(error, stopped=False)
    elif attempt.status == STATUS_IN_FLIGHT:
        # Admitted but no transport evidence ever arrived (local preflight
        # rejection): the call failed without leaving the process.
        status = STATUS_PROVIDER_ERROR
    else:
        status = STATUS_STOPPED_PRE_OUTBOUND
    if status == STATUS_TIMEOUT and not attempt.timeout_phase:
        # Preserve the structured phase carried by the error (header wait,
        # idle window, ...): the attempt ledger keeps the same attribution
        # the consumer-side paths already write directly.
        attempt.timeout_phase = str(getattr(error, "timeout_phase", "") or "")
    attempt.fail(status=status, queue_started=queued_at, run=run)
    # Expose the failed attempt too: post-transport layers (failure usage
    # persistence) need the attempt that just ended. Parse refinement is
    # guarded on status == ok, so this cannot mislabel a transport failure.
    if attempt.outbound:
        last_attempt.set(attempt)


def _adopt_response(attempt: ModelAttempt, response: Any) -> None:
    """Keep identity and usage from what the transport actually returned.

    The per-call observer (pre-normalization) is authoritative when it fired:
    an explicit all-zero usage stays confirmed, an absent usage stays unknown.
    Without observer evidence the returned response object itself proves the
    transport happened; usage then falls back to the non-zero-signal rule
    because LiteLLM synthesizes all-zero Usage for absent provider payloads.
    """
    from src.llm.usage import extract_usage_payload, has_provider_usage_payload

    # A returned response object is itself transport evidence.
    attempt.outbound = True
    attempt.transport_observed = True
    if attempt.usage_presence == "unset":
        payload = extract_usage_payload(response)
        if hasattr(payload, "model_dump"):
            payload = payload.model_dump()
        if isinstance(payload, dict) and has_provider_usage_payload(payload):
            attempt.usage_provided = payload
            attempt.usage_presence = "provided"
        else:
            attempt.usage_provided = {}
    if attempt.wire_model is None:
        # No valid non-empty outbound model was observed (hook never fired,
        # or the pre-call payload carried no usable model): the returned
        # object's model is the best-effort fallback and may be a response
        # alias. An observed request model is never overwritten by it.
        wire_model = str(getattr(response, "model", "") or "")
        attempt.wire_model = wire_model or None
    choice = getattr(response, "choices", None)
    if choice:
        finish = getattr(choice[0], "finish_reason", None)
        attempt.finish_reason = finish
        if finish in {"length", "content_filter"}:
            attempt.status = STATUS_TRUNCATED
    last_attempt.set(attempt)


def _persist_attempt_audit(attempt: ModelAttempt) -> None:
    """Persist this attempt's per-call audit row from inside its lifetime.

    The row decision and write run under the attempt's persist lock — the
    same lock :func:`adopt_raw_stream_usage` holds while it publishes known
    usage — so concurrent finalizers (stream reader, consumer/timeout close)
    cannot interleave an unknown write into a known publication.
    """
    with attempt.persist_lock:
        _write_attempt_audit_locked(attempt)


def _write_attempt_audit_locked(attempt: ModelAttempt) -> None:
    """Audit-row decision and write for one attempt; caller holds ``persist_lock``.

    Exactly one row per attempt: rows with real provider usage (including
    failures that carried provider usage and each parameter-recovery/
    fallback retry) keep their normalized fields; for Agent, report, market review, rerank
    image extraction, sector and probe entries an actual outbound whose provider never
    reported usage still owns one unknown row — the numeric compatibility
    columns keep the legacy 0 representation while the normalized columns
    stay NULL and cache_observation stays ``no_usage``, so dashboards can
    distinguish an explicit known zero from an unreported outbound. Pre-
    outbound terminations write nothing. Agent cancellations after dispatch
    retain an audit row even if the usage tail never arrived.
    A db failure leaves the id None (the row was not written), so a later
    finalize may retry — unchanged failure semantics.
    """
    # The attempt's entry snapshot, not the ContextVar: streams may be
    # consumed after the business scope that created them has exited.
    entry = attempt.entry
    if not entry:
        return
    from src.llm.usage import normalize_litellm_usage
    from src.storage import persist_llm_usage

    # Audit rows keep the requested model identity (consistent with the
    # historical rows); the wire-model distinction lives in the attempt ledger.
    # A settings probe may contain arbitrary unsaved draft identifiers.
    model_for_usage = entry if entry == ENTRY_CHANNEL_TEST else attempt.target_model or attempt.wire_model
    if not model_for_usage or model_for_usage == "error":
        return

    def _write(payload: dict[str, Any]) -> None:
        usage = normalize_litellm_usage(payload, model=model_for_usage)
        # Keep the message fingerprints and business stock attribution the
        # legacy winner-only row carried; every observed attempt row stays
        # equivalent.
        usage.update(attempt.usage_hmac_fields)
        # Callers without stock attribution keep the historical call shape
        # (the stock_code kwarg is omitted entirely, matching the Agent
        # executor's pre-#183 persist contract); ordinary report attempts
        # keep passing their stock attribution explicitly.
        audit_kwargs: dict[str, Any] = {"call_type": entry}
        if attempt.stock_code:
            audit_kwargs["stock_code"] = attempt.stock_code
        row_id = persist_llm_usage(usage, model_for_usage, **audit_kwargs)
        if row_id is not None:
            attempt.usage_record_id = row_id

    if attempt.usage_record_id is not None:
        return
    if attempt.usage_presence == "provided" and attempt.usage_provided:
        _write(attempt.usage_provided)
        return
    # Per-physical-outbound audit: an outbound attempt whose provider never
    # reported usage still gets its row at final state — never earlier, so
    # late raw usage adoption (stream tail, error body) cannot be masked by
    # the usage_record_id guard. Only the entries below retain unknown rows.
    if entry not in (ENTRY_AGENT, ENTRY_ANALYSIS, ENTRY_MARKET_REVIEW, ENTRY_SCREEN_RERANK,
                     ENTRY_VISION, ENTRY_SECTOR, ENTRY_CHANNEL_TEST) or not attempt.outbound:
        return
    if attempt.status == STATUS_CANCELLED_IN_FLIGHT and entry != ENTRY_AGENT:
        return
    _write({})


def adopt_raw_stream_usage(
    attempt: ModelAttempt | None,
    raw_usage: dict[str, Any] | None,
    *,
    observed: bool = False,
) -> None:
    """Adopt provider-actual usage observed at a raw stream iterator.

    Sole adoption boundary for raw stream observations: the sync wrapper's
    chunk hook (:meth:`_LimitedStream._adopt_chunk`) and the async/native
    finalization path both land here, so presence publication, payload
    shaping and the durable audit row share one lock and one code path.

    ``observed`` marks that a raw iterator was really attached and consumed:
    without it the call never reached the stream (e.g. an HTTP error before
    the first chunk) and the absence must stay unset so error-body usage can
    still be adopted.

    Publication (presence + sanitized payload) and the durable audit row are
    one critical section under the attempt's persist lock — the same lock the
    close-side finalize holds for its own row decision — so a concurrent
    close observes either the fully published known payload (its row already
    persisted) or nothing published yet; it can never win the row id with an
    unknown write while a known observation is mid-publication. The sanitizer
    is pure in-memory shaping: no blocking I/O is added inside the lock.
    """
    if not observed or attempt is None:
        return
    from src.llm.usage import sanitized_provider_usage

    with attempt.persist_lock:
        if attempt.usage_presence != "unset":
            return
        if raw_usage is None:  # An explicit empty object carries no counts but was observed.
            attempt.usage_presence = "absent"
            return
        attempt.usage_presence = "provided"
        attempt.usage_provided = sanitized_provider_usage(raw_usage)
        _write_attempt_audit_locked(attempt)


def limited_completion(call: Callable[..., Any], **kwargs: Any) -> Any:
    """Dispatch one sync request; waiting consumes the supplied request timeout."""
    if _admitted.get():
        return call(**kwargs)
    # Queue rejection has no response to refine, even in a copied context.
    last_attempt.set(None)
    started = monotonic()
    attempt = _new_attempt(kwargs)
    collector = attempt_collector.get()
    if collector is not None:
        collector.append(attempt)
    token = current_attempt.set(attempt)
    try:
        response = _limited_completion(call, kwargs, started, attempt)
        if not kwargs.get("stream"):
            # A non-stream response is fully consumed: in_flight ends here.
            if attempt.status == STATUS_IN_FLIGHT:
                attempt.status = STATUS_OK
            run = current_research.get()
            if run is not None and run.stop_reason:
                # The request did leave the process and returned; keep the
                # outbound fact and usage instead of a late success as ok.
                attempt.status = STATUS_CANCELLED_IN_FLIGHT
            _adopt_response(attempt, response)
            _persist_attempt_audit(attempt)
        else:
            # Streams stay in_flight until consumed; identity-only adoption.
            _adopt_response(attempt, response)
        return response
    except BaseException as exc:
        _fail_attempt(attempt, exc, started)
        _persist_attempt_audit(attempt)
        raise
    finally:
        current_attempt.reset(token)


def _limited_completion(call: Callable[..., Any], kwargs: dict[str, Any], started: float, attempt: ModelAttempt) -> Any:
    deadline = _deadline(kwargs)
    slots = _get_slots()
    if run := current_research.get():
        run.emit({"type": "model_queued"})
    while True:
        remaining = _remaining(deadline)
        stop = _request_stop()
        if stop is not None:
            # 请求已关闭：立即退出排队，绝不为已关闭的请求产生出站。
            raise stop
        if slots.acquire(timeout=min(0.05, remaining) if remaining is not None else 0.05):
            break
    stream_owned = False
    release = slots.release
    token = _admitted.set(True)
    try:
        remaining = _remaining(deadline)
        stop = _request_stop()
        if stop is not None:
            # 准入后、物理派发前的最后一次核对：排队期间关闭的请求零出站。
            raise stop
        if remaining is not None:
            kwargs["timeout"] = remaining
        budget_phase = "response_total"
        # Only Agent supplies a separate outer call budget. Ordinary generation
        # uses timeout as its total response window, even with SSE phase caps.
        agent_budget = kwargs.pop("_agent_call_budget", False)
        run = current_research.get()
        response_cap = kwargs.pop("_agent_response_cap", None)
        if response_cap is not None:
            from src.patches.eastmoney_patch import request_deadline

            # Nested text tools may inherit a shorter deadline without an explicit timeout.
            agent_budget = agent_budget or deadline == request_deadline.get() or bool(run and deadline == run.deadline)
        if run is not None:
            from src.config import get_config

            config = run.report_config if run.model_scope and run.report_config else get_config()
            response_cap = min(config.llm_stream_response_timeout, response_cap or float("inf"))
        if response_cap is not None and remaining is not None:
            if run and run.model_scope and deadline == run.deadline:
                budget_phase = "report_budget"
            elif agent_budget and remaining < response_cap:
                budget_phase = "report_budget" if run and deadline == run.deadline else "call_budget"
            kwargs["timeout"] = min(remaining, response_cap)
        release = _start_request(slots, kwargs, started, attempt)
        try:
            response = call(**kwargs)
        except TimeoutError as exc:
            if (attempt.timeout_phase or getattr(exc, "timeout_phase", "")) == "response_total":
                attempt.timeout_phase = budget_phase
            raise
        if kwargs.get("stream"):
            response = _LimitedStream(response, release, attempt, budget_phase=budget_phase)
            stream_owned = True
        return response
    finally:
        _admitted.reset(token)
        if not stream_owned:
            release()
