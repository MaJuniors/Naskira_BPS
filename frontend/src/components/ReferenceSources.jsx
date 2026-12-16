import React, { useState } from "react";
import { BookOpenText, ChevronDown } from "lucide-react";

export default function ReferenceSources({ references }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={`reference-sources${open ? " is-open" : ""}`}>
      <button
        type="button"
        className="reference-sources-toggle"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        <BookOpenText size={13} />
        Sumber dari Referensi AI ({references.length})
        <ChevronDown size={13} className="reference-sources-chevron" />
      </button>
      {open && (
        <ol className="reference-sources-list">
          {references.map((reference, index) => (
            <li key={`${reference.sourceId || reference.name}-${index}`}>
              <div className="reference-sources-head">
                <span className="reference-sources-number">[{index + 1}]</span>
                <strong>{reference.name}</strong>
                {reference.pageLabel && <span>· {reference.pageLabel}</span>}
                <span className={`reference-kind-badge kind-${reference.kind}`}>
                  {reference.kindLabel}
                </span>
              </div>
              <p>{reference.excerpt}</p>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
