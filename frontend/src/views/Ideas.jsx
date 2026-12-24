import { Fragment, useState } from "react";
import { api } from "../api.js";
import { ErrorBox, Note, Notes, Panel, Stat, useAsync } from "../components/common.jsx";
import { dayLabel, money, num, readableDays, strategyLabel } from "../format.js";

// Trade ideas: symbols triggering a strategy with a documented test, and how sure it is.
//
// ## Why the evidence is on the page and not behind a click
//
// A list of tickers is the easiest thing in this application to build and the most
// dangerous thing to show, because it reads as a recommendation whatever the caption
// says. So the strategy's record sits directly under the symbols: the population it was
// tested on, the number of independent blocks, the p-value, and what it was charged to
// trade. Putting that behind a details panel means it is not read, and a list nobody
// reads the numbers on is a tip sheet.
//
// ## Why retired strategies are shown
//
// `gap_down_continuation` scored a z of 7.70 in sample against a multiplicity bar of
// 3.23 and then lost money out of sample. It is the most instructive entry in the
// registry, and a panel that showed only the survivors would look like a list of things
// that work rather than the result of a search that mostly found nothing.
//
// ## Why cost is a column
//
// The edge is a fixed number and the spread is not. The same trigger is worth roughly
// seventy basis points on a large cap and nothing at all on a uranium microcap quoting
// two hundred, so the cost belongs next to the symbol rather than in a footnote.

const STATUS_TONE = {
  supported: "sev sev-good",
  provisional: "sev sev-low",
  retired: "sev sev-quiet",
};

const pct = (value, digits = 2) =>
  value === null || value === undefined ? "-" : `${(value * 100).toFixed(digits)}%`;

function Evidence({ title, evidence, open }) {
  return (
    <>
      {title && <div className="idea-test">{title}</div>}
      <div className="idea-evidence">
        <span>
          <em>Edge</em> {pct(evidence.edge)}
        </span>
        <span>
          <em>p-value</em> {evidence.p_value.toFixed(3)}
        </span>
        <span>
          <em>Independent periods</em> {evidence.blocks}
        </span>
        <span>
          <em>After costs, per trade</em> {pct(evidence.net_return)}
        </span>
      </div>
      <div className="chart-note">
        {readableDays(`Tested on ${evidence.tested_on}. Costs: ${evidence.cost_basis}.`)}
      </div>
      {open && (
        <ul className="idea-caveats">
          {evidence.caveats.map((caveat) => (
            <li key={caveat}>{caveat}</li>
          ))}
        </ul>
      )}
    </>
  );
}

function StrategyCard({ strategy }) {
  const [open, setOpen] = useState(false);
  const { evidence, retest } = strategy;
  const retired = strategy.status === "retired";

  return (
    <div className={`idea-strategy ${retired ? "retired" : ""}`}>
      <div className="idea-strategy-head">
        <span className={STATUS_TONE[strategy.status] || "sev sev-quiet"}>
          {strategy.status}
        </span>
        <strong>{strategy.label}</strong>
        <button type="button" className="link-btn" onClick={() => setOpen(!open)}>
          {open ? "Hide caveats" : "Caveats"}
        </button>
      </div>

      <div className="idea-rationale">{strategy.rationale}</div>

      {evidence && (
        <Evidence
          title={retest && `First test, ${dayLabel(evidence.tested_at)}`}
          evidence={evidence}
          open={open}
        />
      )}
      {retest && (
        <Evidence
          title={`Tested again, ${dayLabel(retest.tested_at)}`}
          evidence={retest}
          open={open}
        />
      )}
    </div>
  );
}

const LEAD_TONE = { passed: "pos", failed: "neg" };

const share = (value, digits = 1) =>
  value == null ? "-" : `${value > 0 ? "+" : ""}${(value * 100).toFixed(digits)}%`;

// Ideas that looked good in a search and are being traded on paper by the daily job, so
// that luck has a chance to show itself before any money is involved.
function LeadsPanel() {
  const { data } = useAsync(() => api.leads().catch(() => null), [], { cacheKey: "leads" });
  if (!data) return null;
  return (
    <Panel
      title="On trial"
      right={<span className="muted">paper trades since {dayLabel(data.leads[0]?.since)}</span>}
    >
      <Note>
        These looked good on past data and are not proven. Each is traded on paper every
        day at the quoted bid and ask. A verdict needs {data.min_weeks} weeks and{" "}
        {data.min_trades} closed trades.
      </Note>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th className="left">Lead</th>
              <th>Open</th>
              <th>Closed</th>
              <th>Won</th>
              <th title="Average return per dollar at risk, after paying the spread">Average</th>
              <th>Weeks</th>
              <th className="left">Verdict</th>
            </tr>
          </thead>
          <tbody>
            {data.leads.map((lead) => (
              <tr key={lead.key}>
                <td className="left lead-cell">
                  <strong>{lead.title}</strong>
                  <div className="muted">{lead.rule}</div>
                  <div className="muted">In the search: {lead.found}</div>
                  {lead.holding.length > 0 && (
                    <div className="muted">Holding {lead.holding.slice(0, 12).join(", ")}</div>
                  )}
                </td>
                <td>{lead.open}</td>
                <td>{lead.closed}</td>
                <td>{lead.win_rate == null ? "-" : `${Math.round(lead.win_rate * 100)}%`}</td>
                <td>{share(lead.average)}</td>
                <td>{lead.weeks}</td>
                <td className={`left ${LEAD_TONE[lead.verdict] || "muted"}`}>{lead.verdict}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

export default function Ideas({ onSelect }) {
  const [freshness, setFreshness] = useState(3);
  const ideas = useAsync(() => api.ideas({ freshness, provisional: true }), [freshness], {
    cacheKey: `ideas|${freshness}`,
  });

  const rows = ideas.data?.ideas || [];
  const strategies = ideas.data?.strategies || [];
  const statusOf = (key) => strategies.find((item) => item.key === key)?.status;

  return (
    <>
      <Panel
        title="Triggering now"
        right={
          <label className="inline-control">
            Within
            <select
              value={freshness}
              onChange={(event) => setFreshness(Number(event.target.value))}
            >
              {[0, 1, 3, 5, 10].map((value) => (
                <option key={value} value={value}>
                  {value === 0 ? "today" : `${value} sessions`}
                </option>
              ))}
            </select>
          </label>
        }
      >
        <ErrorBox error={ideas.error} onRetry={ideas.reload} />
        {ideas.loading && <div className="loading">Evaluating...</div>}

        {!ideas.loading && rows.length === 0 && (
          <div className="empty-state">
            Nothing has triggered. That is the normal state: the rule fires on a few percent of
            symbol-days.
          </div>
        )}

        {rows.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th className="left">Symbol</th>
                  <th className="left">Triggered</th>
                  <th>Price</th>
                  <th title="This symbol's own estimated round trip spread.">Cost</th>
                  <th>Hold</th>
                  <th className="left">Strategy</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <Fragment key={`${row.symbol}:${row.strategy}`}>
                  <tr>
                    <td className="left">
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => onSelect(row.symbol)}
                      >
                        {row.symbol}
                      </button>
                    </td>
                    <td className="left muted">
                      {row.age === 0 ? "today" : `${row.age} sessions ago`}
                    </td>
                    <td>{num(row.price)}</td>
                    {/* Coloured against the edge it has to be paid out of: a spread wider
                        than the measured edge means this trigger is not worth taking on
                        this symbol, whatever the strategy's average says. */}
                    <td className={row.cost_bp > 71 ? "neg" : ""}>
                      {row.cost_bp.toFixed(0)} bp
                    </td>
                    <td>{row.horizon}d</td>
                    <td className="left muted first-cap">
                      {strategyLabel(row.strategy)}
                      {statusOf(row.strategy) === "provisional" && ", provisional"}
                    </td>
                  </tr>
                  {(row.spread_plan || row.spread_plan_note) && (
                    <tr>
                      <td colSpan={6} className="left">
                        <SpreadPlan plan={row.spread_plan} note={row.spread_plan_note} />
                      </td>
                    </tr>
                  )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <Notes items={ideas.data?.notes || []} />

        {rows.length > 0 && (
          <div className="chart-note">
            Entry is the next open after the trigger, which is how these were tested. A
            cost above the strategy&apos;s measured edge is marked red: on that symbol the
            spread eats the whole thing.
          </div>
        )}
      </Panel>

      <Panel title="Why these are listed">
        <Note>
          Every strategy is shown with its test results. Provisional means the tests disagree
          or have not confirmed it, so its triggers are something to look into and not a
          reason to trade.
        </Note>
        {strategies.map((strategy) => (
          <StrategyCard key={strategy.key} strategy={strategy} />
        ))}
      </Panel>

      <LeadsPanel />
    </>
  );
}


// The call debit spread for one oversold bounce trigger, written as the order to place.
//
// The fill guidance sits on the same line as the strikes, not in a footnote, because the
// overnight study found the fill and not the signal decides whether this trade makes
// money: +11.7% a trade at 5% of the debit given up each way, -8.8% at 15%. A plan that
// showed strikes and buried the walk-away price would be showing the less important half.
const strike = (value) => num(value, value % 1 ? 1 : 0);

function SpreadPlan({ plan, note }) {
  if (!plan) {
    return <div className="chart-note">No spread plan: {note}</div>;
  }
  return (
    <div className="spread-plan">
      <div className="legs">
        <span className="leg buy">
          <em>Buy</em> {strike(plan.long_strike)} call
        </span>
        <span className="leg sell">
          <em>Sell</em> {strike(plan.short_strike)} call
        </span>
        <span className="spread-expiry">
          Expires {dayLabel(plan.expiry)}, {plan.dte} days
        </span>
      </div>
      <div className="stats">
        <Stat label="debit" value={num(plan.debit)} hint={plan.quoted ? "mid" : "model estimate"} />
        <Stat label="limit" value={num(plan.limit)} hint="most to offer" />
        <Stat label="walk away above" value={num(plan.walk_away)} />
        <Stat label="max loss" value={money(plan.max_loss)} />
        <Stat label="enter" value={dayLabel(plan.entry_session, { year: false })} hint="at the open" />
        <Stat
          label="exit"
          value={dayLabel(plan.exit_session, { year: false })}
          hint="at the close, win or lose"
        />
      </div>
      {plan.market_too_wide && (
        <div className="neg">
          Quoted market too wide: paying it costs {num(plan.natural)}.
        </div>
      )}
      <Notes items={[...plan.notes, plan.status]} />
    </div>
  );
}
