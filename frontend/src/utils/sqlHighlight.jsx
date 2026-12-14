const KEYWORDS = new Set(
  ("select from where group by having order limit offset join inner left right outer cross full on using as and or not in is null like between exists " +
    "distinct union all intersect except with case when then else end asc desc over partition rows range unbounded preceding following current row " +
    "interval true false explain insert into values update set delete create table alter add drop truncate index view column if exists primary key foreign references unique default").split(" ")
);
const TOKEN = /(--[^\n]*|\/\*[\s\S]*?\*\/)|('(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.)*")|(`[^`]*`)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_][A-Za-z0-9_]*\b)(\s*\()?|([\s\S])/g;

/** Tiny dependency-free SQL highlighter. Returns React nodes; text is never injected as HTML. */
export function highlightSql(sql) {
  const out = [];
  let m;
  let key = 0;
  TOKEN.lastIndex = 0;
  while ((m = TOKEN.exec(sql)) !== null) {
    const [full, comment, str, ident, num, word, call] = m;
    if (comment) out.push(<span key={key++} className="tok-comment">{full}</span>);
    else if (str) out.push(<span key={key++} className="tok-string">{full}</span>);
    else if (ident) out.push(<span key={key++} className="tok-ident">{full}</span>);
    else if (num) out.push(<span key={key++} className="tok-number">{full}</span>);
    else if (word) {
      if (KEYWORDS.has(word.toLowerCase())) out.push(<span key={key++} className="tok-keyword">{word}{call || ""}</span>);
      else if (call) out.push(<span key={key++} className="tok-func">{word}{call}</span>);
      else out.push(word);
    } else out.push(full);
  }
  return out;
}
