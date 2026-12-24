import { api } from "../api.js";
import { money, pct } from "../format.js";
import { clock, runState } from "../rounds.js";
import { usePoll } from "../usePoll.js";
import { Panel, Stat } from "./common.jsx";

const title = (side) => (side === "up" ? "Up" : "Down");
const cents = (price) => `${(price * 100).toFixed(0)}¢`;
const signed = (value, digits = 0) => `${value < 0 ? "-" : "+"}${money(Math.abs(value), digits)}`;
const signedPct = (value) => `${value > 0 ? "+" : ""}${pct(value, 1)}`;

function words({ state, run, since, opensIn }, bet) {
  const next = clock(opensIn);
  switch (state) {
    case "off":
      return ["Not watching", "Start Epicfin with its usual shortcut to log bets."];
    case "starting":
      return ["Starting", "Reading the last four hours of prices."];
    case "old":
      return ["Prices have stopped", "Nothing can trigger until they come back."];
    case "bet":
    case "late": {
      const paid = bet?.price ? ` Paper bet placed at ${cents(bet.price)}.` : "";
      return state === "bet"
        ? [`Big run. The rule bets ${title(run.side)}`, `Round opened ${Math.floor(since)}s ago.${paid}`]
        : [`Triggered: ${title(run.side)}`, `Too late to follow, later buys did worse.${paid}`];
    }
    case "ready":
      return [`Get ready: ${title(run.side)} if this holds`, `The next round opens in ${next}.`];
    case "over":
      return ["Big run under way", `It only counts if it holds when the next round opens in ${next}.`];
    default:
      return ["No big run", `The next round opens in ${next}.`];
  }
}

function Bets({ bets }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th className="left">Round</th>
            <th className="left">Bet</th>
            <th>Run</th>
            <th>Paid</th>
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          {bets.map((bet) => (
            <tr key={bet.slug}>
              <td className="left muted">
                {new Date(bet.opens * 1000).toLocaleString([], {
                  month: "short",
                  day: "numeric",
                  hour: "numeric",
                  minute: "2-digit",
                })}
              </td>
              <td className="left">{title(bet.side)}</td>
              <td>{signed(bet.move)}</td>
              <td>{bet.price == null ? "No price" : cents(bet.price)}</td>
              <td className={bet.won == null ? "muted" : bet.won ? "pos" : "neg"}>
                {bet.price == null ? "-" : bet.won == null ? "Open" : signedPct(bet.result)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Bet against a big run: the alert, and the rule's paper bets. */
export default function BigRun() {
  const { answer, failed, now } = usePoll(api.bigRun);
  if (!answer) {
    return (
      <Panel title="Big run alert">
        <div className="chart-note">{failed ? "Epicfin is not answering." : "Reading."}</div>
      </Panel>
    );
  }
  // An answer that has stopped coming cannot be left saying "bet".
  const found = failed && now - answer.at > 4 ? { state: "old", opensIn: 0 } : null;
  const view = found ?? runState(answer, now + answer.now - answer.at);
  const { run } = view;
  const latest = answer.recent[0];
  const [head, detail] = words(view, run && latest?.opens === run.at ? latest : null);
  const { record } = answer;

  return (
    <Panel title="Big run alert" right={<span className="muted">paper bets, no real money</span>}>
      <div className={`big-run ${view.state}`}>
        <strong role="status">{head}</strong>
        <p>{detail}</p>
        {run && (
          <>
            <div className="meter">
              <span style={{ width: `${Math.min(100, (100 * Math.abs(run.move)) / run.needed)}%` }} />
            </div>
            <p>
              Moved {signed(run.move)} in 15 minutes. It takes {money(run.needed, 0)}.
            </p>
          </>
        )}
      </div>

      <div className="stats">
        <Stat label="bets settled" value={record.settled} hint={record.open ? `${record.open} open` : null} />
        <Stat
          label="won"
          value={record.won == null ? "-" : pct(record.won, 1)}
          hint={record.needed == null ? null : `needs ${pct(record.needed, 1)}`}
        />
        <Stat
          label="average return"
          value={record.average == null ? "-" : signedPct(record.average)}
          tone={record.average == null ? "" : record.average >= 0 ? "pos" : "neg"}
        />
        <Stat
          label={`profit at $${answer.stake} a bet`}
          value={record.settled ? signed(record.profit, 2) : "-"}
          tone={!record.settled ? "" : record.profit >= 0 ? "pos" : "neg"}
        />
      </div>

      {answer.recent.length > 0 && <Bets bets={answer.recent} />}

      <div className="chart-note">
        When bitcoin has moved twice its normal 15 minute move as a 5 minute round opens, the rule
        bets the other way and holds to the end. In past data it made +1.1% a bet, which could still
        be luck. Bets are logged only while Epicfin is running
        {record.missed ? `, and ${record.missed} found nothing to buy` : ""}.
      </div>
    </Panel>
  );
}
