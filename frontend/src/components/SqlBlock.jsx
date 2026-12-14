import { useState } from "react";
import { Check, Copy, Download, Play } from "lucide-react";
import { highlightSql } from "../utils/sqlHighlight";
import { safeSqlFilename, saveBlob } from "../services/api";
import { Spinner } from "./Feedback";

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  }
}

/** Syntax-highlighted SQL with copy / download / execute actions. */
export default function SqlBlock({ sql, onExecute, executing, executeLabel = "Execute query", filename = "query", disabledReason }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    if (await copyText(sql)) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }
  };

  return (
    <div>
      <div className="code mono">
        <pre>{highlightSql(sql)}</pre>
      </div>
      <div className="code-actions">
        <button className="btn sm" onClick={handleCopy}>
          {copied ? <Check size={14} /> : <Copy size={14} />} {copied ? "Copied" : "Copy SQL"}
        </button>
        <button className="btn sm" onClick={() => saveBlob(new Blob([sql + "\n"], { type: "text/plain" }), safeSqlFilename(filename))}>
          <Download size={14} /> Download .sql
        </button>
        {onExecute && (
          <button className="btn sm primary" onClick={onExecute} disabled={executing || !!disabledReason} title={disabledReason || ""}>
            {executing ? <Spinner /> : <Play size={14} />} {executeLabel}
          </button>
        )}
      </div>
    </div>
  );
}
