import React from "react";

const MODE_LABEL = {
  jupyter: "Jupyter + SSH",
  ssh: "SSH",
  entrypoint: "Entrypoint",
};
const MODE_HELP = {
  jupyter: "Browser notebook with a terminal. SSH as well.",
  ssh: "Interactive shell over SSH. Bring your own stack.",
  entrypoint: "Runs the image's own entrypoint. No shell set up for you.",
};

/** Choosing what to run comes before choosing what to run it on. */
export default function TemplatePicker({ templates, selected, onSelect, onClear }) {
  if (selected) {
    return (
      <div className="card template-slot chosen">
        <div className="tslot-head">
          <span className="tslot-label">Template</span>
          <button className="sm ghost" onClick={onClear}>
            Change
          </button>
        </div>
        <div className="tslot-name">{selected.name}</div>
        <div className="tslot-desc">{selected.description}</div>
        <div className="tslot-meta">
          <span className={`pill mode-${selected.launch_mode}`}>
            {MODE_LABEL[selected.launch_mode]}
          </span>
          <span className="pill p-mute">{selected.recommended_disk_gb} GB disk</span>
          {(selected.ports || []).length > 0 && (
            <span className="pill p-mute">{selected.ports.length} ports</span>
          )}
        </div>
        <code className="tslot-image">{selected.image}</code>
        {selected.extra_filters && Object.keys(selected.extra_filters).length > 0 && (
          <div className="tslot-filter">
            Only shows machines matching {JSON.stringify(selected.extra_filters)}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="card template-slot">
      <div className="tslot-label">Template</div>
      <p className="sub" style={{ margin: "6px 0 14px" }}>
        Pick a stack first. It sets the image, how you connect, and which
        machines are even eligible.
      </p>
      <div className="tgrid">
        {templates.map((t) => (
          <button key={t.id} className="tcard" onClick={() => onSelect(t)}>
            <div className="tcard-top">
              <span className={`pill mode-${t.launch_mode}`}>
                {MODE_LABEL[t.launch_mode]}
              </span>
              {t.recommended && <span className="pill p-ok">recommended</span>}
            </div>
            <div className="tcard-name">{t.name}</div>
            <div className="tcard-desc">{t.description}</div>
            <div className="tcard-mode">{MODE_HELP[t.launch_mode]}</div>
            <code className="tcard-image">{t.image}</code>
          </button>
        ))}
      </div>
      {!templates.length && <div className="empty">No templates available.</div>}
    </div>
  );
}
