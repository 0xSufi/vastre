import React, { useEffect, useRef, useState } from "react";

/**
 * The gate in front of every admin mutation.
 *
 * The API refuses a reason shorter than 8 characters, so the UI has to make
 * writing one feel like part of the action rather than a toll. Two choices
 * follow from that: the reason field is focused on open, and the text under it
 * says who reads it later — a field explained as "required" gets "asdfasdf",
 * a field explained as "this is what someone reads when asking why this
 * happened" gets a sentence.
 *
 * `children` is where a caller puts what the operator must look at before
 * agreeing: for a destroy, that is the settlement.
 */
export default function ReasonDialog({
  title,
  verb = "Confirm",
  danger = false,
  busy = false,
  error = null,
  children,
  onConfirm,
  onCancel,
}) {
  const [reason, setReason] = useState("");
  const box = useRef(null);

  useEffect(() => {
    box.current?.focus();
  }, []);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape" && !busy) onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel, busy]);

  const short = reason.trim().length < 8;

  return (
    <div className="modal-scrim" onMouseDown={(e) => e.target === e.currentTarget && !busy && onCancel()}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
        <h3 className={danger ? "modal-title danger" : "modal-title"}>{title}</h3>

        {children}

        <label className="field modal-reason">
          <span className="modal-label">Reason</span>
          <textarea
            ref={box}
            rows={2}
            value={reason}
            placeholder="e.g. host reports thermal throttling, ticket 412"
            onChange={(e) => setReason(e.target.value)}
          />
          <span className="modal-hint">
            Recorded in the audit log against your account. This is what someone
            reads when they ask why this happened.
          </span>
        </label>

        {error ? <div className="err">{error}</div> : null}

        <div className="modal-actions">
          <button className="ghost" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button
            className={danger ? "danger" : "primary"}
            disabled={short || busy}
            onClick={() => onConfirm(reason.trim())}
            title={short ? "Write a reason of at least 8 characters first" : undefined}
          >
            {busy ? "Working…" : verb}
          </button>
        </div>
      </div>
    </div>
  );
}
