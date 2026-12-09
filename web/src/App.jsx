/*
  The DropCast page: a product grid, one page per product, and an Advanced page
  for writing queries. The address bar picks the view (#/, #/<asin>,
  #/advanced). The grid and Advanced stay mounted while hidden, so their
  filters and drafts survive a visit to a product page. Styles: index.html.
*/
import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";

const money = (v) => (v == null ? "—" : `$${Number(v).toFixed(2)}`);
const pct = (v) => `${Math.round(v * 100)}%`;
const getJson = (url) =>
  fetch(url).then(async (r) => {
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || r.statusText);
    return body;
  });

// The drop chance in words; the tone picks the colour.
function verdict(p) {
  if (p == null) return ["No forecast", "low"];
  if (p >= 0.6) return ["Likely to drop", "high"];
  if (p >= 0.3) return ["Might drop", "mid"];
  return ["Likely to stay", "low"];
}

function App() {
  const [route, setRoute] = useState(location.hash.slice(2));
  useEffect(() => {
    const on = () => {
      setRoute(location.hash.slice(2));
      scrollTo(0, 0);
    };
    addEventListener("hashchange", on);
    return () => removeEventListener("hashchange", on);
  }, []);
  const advanced = route === "advanced";

  return (
    <>
      <header>
        <a className="logo" href="#/">DropCast</a>
        <nav>
          <a className={advanced ? "" : "on"} href="#/">Products</a>
          <a className={advanced ? "on" : ""} href="#/advanced">Advanced</a>
        </nav>
      </header>
      <Ticker />
      <main>
        <div hidden={route !== ""}><Browse /></div>
        <div hidden={!advanced}><Advanced /></div>
        {route && !advanced && <Product asin={route} />}
      </main>
    </>
  );
}

/* Ticker: the week's biggest real price moves, scrolling slowly under the header. */
function Ticker() {
  const [moves, setMoves] = useState([]);
  useEffect(() => void getJson("/api/movers").then(setMoves).catch(() => {}), []);
  if (!moves.length) return null;
  const items = moves.map((m) => (
    <a key={m.asin} href={`#/${m.asin}`} className={m.change_pct < 0 ? "down" : "up"}>
      <b>{m.change_pct < 0 ? "▼" : "▲"} {Math.abs(m.change_pct)}%</b> {m.title.slice(0, 40)} <i>{money(m.price)}</i>
    </a>
  ));
  return (
    <div className="ticker">
      <span className="ticker-label">7-day movers</span>
      <div className="ticker-track">
        <div>{items}{items}</div>
      </div>
    </div>
  );
}

/*
  Browse: a ranked list. A dropdown picks the ranking (most likely to drop, or the
  week's biggest drops and rises), chips pick a category, 48 rows at a time.
*/
const TABS = [["drop", "Most likely to drop"], ["fall", "Biggest drops"], ["rise", "Biggest rises"]];

function Browse() {
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("drop");
  const [category, setCategory] = useState(0);
  const [categories, setCategories] = useState([]);
  const [list, setList] = useState({ items: [], total: 0 });
  const [busy, setBusy] = useState(false);

  useEffect(() => void getJson("/api/categories").then(setCategories), []);

  function load(offset) {
    setBusy(true);
    getJson(`/api/products?${new URLSearchParams({ q, sort, category, offset })}`)
      .then((r) => setList((old) => ({ ...r, items: offset ? [...old.items, ...r.items] : r.items })))
      .finally(() => setBusy(false));
  }

  useEffect(() => {
    const t = setTimeout(() => load(0), 250); // wait for a pause in typing
    return () => clearTimeout(t);
  }, [q, sort, category]);

  const asOf = list.as_of && new Date(list.as_of + "T00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });

  return (
    <>
      <div className="controls">
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search products or brands" />
        <select value={sort} onChange={(e) => setSort(e.target.value)}>
          {TABS.map(([k, name]) => <option key={k} value={k}>{name}</option>)}
        </select>
      </div>
      <div className="chips">
        {[{ category_id: 0, name: "All" }, ...categories].map((c) => (
          <button key={c.category_id} className={c.category_id === category ? "chip on" : "chip"}
                  onClick={() => setCategory(c.category_id)}>
            {c.name}
          </button>
        ))}
      </div>
      <div className="list">
        <div className="row head">
          <span>#</span><span /><span>Product</span><span>90 days</span>
          <span>Price</span><span>7-day change</span><span>Drop chance</span>
        </div>
        {list.items.map((p, i) => <Row key={p.asin} p={p} rank={i + 1} end={list.as_of} />)}
      </div>
      <div className="more">
        {list.items.length < list.total && (
          <button className="btn" disabled={busy} onClick={() => load(list.items.length)}>Show more</button>
        )}
        <span className="status">
          {busy ? "Loading…" : `${list.items.length} of ${list.total}`}{asOf && ` · prices as of ${asOf}`}
        </span>
      </div>
    </>
  );
}

/* Row: rank, photo and name, a 90-day chart, the price and its 7-day change, and the drop chance as a score circle. */
function Row({ p, rank, end }) {
  const [label, tone] = verdict(p.prob_drop);
  const c = p.change_pct;
  const dir = !c ? "flat" : c < 0 ? "down" : "up";
  return (
    <a className="row" href={`#/${p.asin}`}>
      <span className="rank">{rank}</span>
      <span className="photo">{p.image_url && <img src={p.image_url} alt="" loading="lazy" />}</span>
      <span className="who">
        <b>{p.title}</b>
        <small>{[p.brand, p.category].filter(Boolean).join(" · ")}</small>
      </span>
      <Spark values={p.spark} end={end} tone={dir === "down" ? "high" : dir === "up" ? "mid" : "low"} />
      <span className="px">{money(p.price)}</span>
      <span className={`pill ${dir}`}>{c == null ? "—" : `${c > 0 ? "+" : ""}${c.toFixed(1)}%`}</span>
      <span className={`score ${tone}`} title={label}>
        <i>{p.prob_drop == null ? "—" : Math.round(p.prob_drop * 100)}</i>
        <small>{label}</small>
      </span>
    </a>
  );
}

/* Forecast: the drop chance as a big number, read like a weather forecast. */
function Forecast({ p, label, tone, long }) {
  if (p == null) return <div className="forecast low"><span>{label}</span></div>;
  return (
    <div className={`forecast ${tone}`}>
      <strong>{pct(p)}</strong>
      <span>
        <em>{label}</em>
        {long ? "chance the price falls 10% or more in the next 14 days" : "chance of a 10%+ drop"}
      </span>
    </div>
  );
}

/* Spark: one price per day for 90 days as a step line over a soft fill; gaps are days with no offer. */
function Spark({ values = [], tone, end }) {
  const [hover, setHover] = useState(null);   // index of the day under the cursor
  const vals = values.filter((v) => v != null);
  if (vals.length < 2) return <svg className="spark" />;
  const lo = Math.min(...vals), hi = Math.max(...vals) + 0.01;
  const x = (i) => (i / (values.length - 1)) * 200;
  const y = (v) => 4 + (1 - (v - lo) / (hi - lo)) * 36;
  let line = "", area = "", start = null;
  values.forEach((v, i) => {
    const next = values[i + 1];
    if (v == null) return;
    if (start == null) {
      start = x(i);
      line += `M${x(i)},${y(v)}`;
    }
    const step = next == null ? `H${x(Math.min(i + 1, values.length - 1))}` : `H${x(i + 1)}V${y(next)}`;
    line += step;
    if (next == null) {                       // close this stretch's fill down to the baseline
      area += line.slice(line.lastIndexOf("M")) + `V44H${start}Z`;
      start = null;
    }
  });
  const move = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    setHover(Math.round(((e.clientX - r.left) / r.width) * (values.length - 1)));
  };
  const day = (i) => new Date(Date.parse(end + "T00:00") - (values.length - 1 - i) * 864e5)
    .toLocaleDateString(undefined, { month: "short", day: "numeric" });
  return (
    <span className="spark-box" onMouseMove={move} onMouseLeave={() => setHover(null)}>
      <svg className={`spark ${tone}`} viewBox="0 0 200 44" preserveAspectRatio="none">
        <path className="area" d={area} />
        <path d={line} />
        {hover != null && <line x1={x(hover)} x2={x(hover)} y1="0" y2="44" />}
      </svg>
      {values[hover] != null && (
        <span className="tip" style={{ left: `${(100 * hover) / (values.length - 1)}%` }}>
          {money(values[hover])} · {day(hover)}
        </span>
      )}
    </span>
  );
}

/* Product: details (from MongoDB) and forecast, a price chart, and the raw MongoDB document. */
function Product({ asin }) {
  const [days, setDays] = useState(365);
  const [p, setP] = useState(null);
  const [raw, setRaw] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    getJson(`/api/products/${asin}?days=${days}`).then(setP).catch((e) => setError(e.message));
  }, [asin, days]);

  if (error) return <p className="error">{error}</p>;
  if (!p) return <p className="status">Loading…</p>;
  const [label, tone] = verdict(p.prob_drop);

  return (
    <>
      <a className="back" href="#/" onClick={(e) => history.length > 1 && (e.preventDefault(), history.back())}>
        ← All products
      </a>
      <div className="product">
        <div className="imgbox">{p.image_url && <img src={p.image_url} alt="" />}</div>
        <div>
          <h2>{p.title}</h2>
          <div className="meta">
            {p.brand} · {p.category_path.join(" › ")} ·{" "}
            <a href={`https://www.amazon.com/dp/${p.asin}`} target="_blank" rel="noreferrer">Amazon</a>
          </div>
          <div className="now">{money(p.price)} <small>lowest new price</small></div>
          <Forecast p={p.prob_drop} label={label} tone={tone} long />
          <div className="facts">
            <div>
              <span>Rating</span>
              {p.rating ? `${p.rating} ★${p.reviews ? ` (${p.reviews.toLocaleString()})` : ""}` : "—"}
            </div>
            <div><span>Best-seller rank</span>{p.rank ? `#${p.rank.toLocaleString()}` : "—"}</div>
          </div>
        </div>
      </div>

      <div className="section-head">
        <h3>Price history</h3>
        <span className="seg">
          {[[90, "3 months"], [365, "1 year"], [1095, "3 years"]].map(([d, name]) => (
            <button key={d} className={d === days ? "on" : ""} onClick={() => setDays(d)}>{name}</button>
          ))}
        </span>
      </div>
      <Chart history={p.history} />

      <details onToggle={(e) => e.target.open && !raw &&
        getJson(`/api/products/${asin}/raw`).then(setRaw).catch((err) => setRaw({ error: err.message }))}>
        <summary>Raw product data (MongoDB)</summary>
        {raw ? <pre>{JSON.stringify(raw, null, 2)}</pre> : <p>Loading…</p>}
      </details>
    </>
  );
}

/* Chart: lowest new price and Amazon's own price as step lines over the chosen period. */
const W = 900, H = 240, PAD = 50;

function Chart({ history }) {
  const [hover, setHover] = useState(null);   // [time, price] under the cursor
  const all = [...history.NEW, ...history.AMAZON];
  const vals = all.map((p) => p[1]).filter((v) => v != null);
  if (!vals.length) return <p className="status">No price history for this period.</p>;
  const times = all.map((p) => Date.parse(p[0]));
  const t0 = Math.min(...times), t1 = Math.max(...times) + 1;
  const lo = Math.min(...vals) * 0.9, hi = Math.max(...vals) * 1.1;
  const x = (t) => PAD + ((t - t0) / (t1 - t0)) * (W - PAD - 10);
  const y = (v) => 10 + (1 - (v - lo) / (hi - lo)) * (H - 40);
  const path = (pts) => {
    let d = "", last = null;
    for (const [ts, v] of pts) {
      if (last != null) d += `H${x(Date.parse(ts))}`;
      if (v != null) d += last == null ? `M${x(Date.parse(ts))},${y(v)}` : `V${y(v)}`;
      last = v;
    }
    return last == null ? d : d + `H${x(t1)}`;
  };
  const date = (t) => new Date(t).toLocaleDateString(undefined, { month: "short", year: "numeric" });
  const move = (e) => {   // cursor position -> time -> the lowest new price in effect then
    const r = e.currentTarget.getBoundingClientRect();
    const t = t0 + ((((e.clientX - r.left) / r.width) * W - PAD) / (W - PAD - 10)) * (t1 - t0);
    const p = history.NEW.findLast((q) => Date.parse(q[0]) <= t);
    setHover(p?.[1] != null && t < t1 ? [t, p[1]] : null);
  };

  return (
    <div className="chart">
      <svg viewBox={`0 0 ${W} ${H}`} onMouseMove={move} onMouseLeave={() => setHover(null)}>
        {[lo, (lo + hi) / 2, hi].map((v) => (
          <g key={v}>
            <line x1={PAD} x2={W - 10} y1={y(v)} y2={y(v)} />
            <text x={PAD - 8} y={y(v) + 4} textAnchor="end">${v.toFixed(0)}</text>
          </g>
        ))}
        <text x={PAD} y={H - 6}>{date(t0)}</text>
        <text x={W - 10} y={H - 6} textAnchor="end">{date(t1)}</text>
        <path className="amazon" d={path(history.AMAZON)} />
        <path className="new" d={path(history.NEW)} />
        {hover && (
          <g className="hover">
            <line x1={x(hover[0])} x2={x(hover[0])} y1={10} y2={H - 30} />
            <circle cx={x(hover[0])} cy={y(hover[1])} r="4" />
            <text x={x(hover[0]) + (x(hover[0]) > W / 2 ? -8 : 8)} y={y(hover[1]) - 10}
                  textAnchor={x(hover[0]) > W / 2 ? "end" : "start"}>
              {money(hover[1])} · {new Date(hover[0]).toLocaleDateString(undefined, { dateStyle: "medium" })}
            </text>
          </g>
        )}
      </svg>
      <div className="legend"><i className="new" />Lowest new price <i className="amazon" />Sold by Amazon</div>
    </div>
  );
}

/*
  Advanced: write SQL for PostgreSQL or DuckDB, or a JSON find / aggregate for
  MongoDB, and run it read-only. The side panel lists tables and columns; a
  click inserts a column, a double-click a table. Ctrl+Enter runs.
*/
const EXAMPLES = {
  postgres: `SELECT c.name AS category, count(*) AS products, round(avg(pr.prob_drop), 2) AS avg_drop_chance
FROM products p
JOIN categories c ON c.category_id = p.root_category_id
JOIN predictions pr USING (asin)
GROUP BY c.name
ORDER BY avg_drop_chance DESC;`,
  duckdb: `SELECT year(ts) AS year, round(avg(price_cents) / 100, 2) AS avg_new_price, count(*) AS price_changes
FROM price_history
WHERE price_type = 'NEW' AND price_cents IS NOT NULL
GROUP BY 1
ORDER BY 1;`,
  mongo: `{
  "collection": "products",
  "aggregate": [
    { "$group": { "_id": "$brand", "products": { "$sum": 1 } } },
    { "$sort": { "products": -1 } },
    { "$limit": 15 }
  ]
}`,
};

function Advanced() {
  const [engine, setEngine] = useState("postgres");
  const [drafts, setDrafts] = useState(EXAMPLES);
  const [schemas, setSchemas] = useState({});
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const editor = useRef();
  const text = drafts[engine];
  const setText = (t) => setDrafts({ ...drafts, [engine]: t });

  useEffect(() => {
    if (!schemas[engine]) getJson(`/api/schema?engine=${engine}`).then((s) => setSchemas((a) => ({ ...a, [engine]: s })));
  }, [engine]);

  function insert(word) {
    const { selectionStart: a, selectionEnd: b } = editor.current;
    setText(text.slice(0, a) + word + text.slice(b));
    editor.current.focus();
  }

  async function run() {
    setBusy(true);
    const r = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ engine, query: text }),
    });
    setResult(await r.json());
    setBusy(false);
  }

  return (
    <>
      <div className="section-head">
        <h3>Query the warehouses</h3>
        <span className="seg">
          {[["postgres", "PostgreSQL"], ["duckdb", "DuckDB"], ["mongo", "MongoDB"]].map(([k, name]) => (
            <button key={k} className={k === engine ? "on" : ""} onClick={() => { setEngine(k); setResult(null); }}>
              {name}
            </button>
          ))}
        </span>
      </div>
      <div className="adv">
        <aside className="schema">
          {(schemas[engine] || []).map((t) => (
            <details key={t.name}>
              <summary onDoubleClick={() => insert(t.name)}>
                {t.name}
                <small>{engine === "postgres" && "~"}{t.rows?.toLocaleString()}</small>
              </summary>
              {t.columns.map(([name, type]) => (
                <div key={name} className="col" onClick={() => insert(name)}>
                  {name} <small>{type}</small>
                </div>
              ))}
            </details>
          ))}
        </aside>
        <div>
          <textarea ref={editor} className="editor" spellCheck={false} value={text} rows={10}
                    onChange={(e) => setText(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && e.ctrlKey && (e.preventDefault(), run())} />
          <div className="run-row">
            <button className="btn primary" disabled={busy} onClick={run}>{busy ? "Running…" : "Run"}</button>
            <span className="status">Ctrl+Enter · read-only · up to 500 rows · double-click a table to insert it</span>
          </div>
          {result?.error && <p className="error">{result.error}</p>}
          {result?.rows && (
            <>
              <div className="results">
                <table>
                  <thead><tr>{result.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                  <tbody>
                    {result.rows.map((r, i) => (
                      <tr key={i}>
                        {r.map((v, j) => <td key={j} className={typeof v === "number" ? "n" : ""}>{String(v)}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="status">
                {result.rows.length} rows{result.truncated && " (more not shown)"} · {result.seconds} s
              </p>
            </>
          )}
        </div>
      </div>
    </>
  );
}

createRoot(document.getElementById("root")).render(<App />);
