import { api } from "../api.js";
import { pct } from "../format.js";
import { LIGHTS, clock, lightOf } from "../rounds.js";
import { usePoll } from "../usePoll.js";
import { Panel } from "./common.jsx";

const NAMES = { "5m": "5 minutes", "15m": "15 minutes", "1h": "1 hour" };

const cents = (price) => (price == null ? "-" : `${(price * 100).toFixed(price < 0.1 || price > 0.9 ? 1 : 0)}¢`);

function Side({ name, side, state }) {
  const light = lightOf(side, state);
  const fresh = light === side.light;
  return (
    <div className={`price-light ${light}`}>
      <span className="lamp" aria-hidden="true" />
      <span className="name">{name}</span>
      <span className="paid">{cents(side.price)}</span>
      <span className="verdict">{LIGHTS[light]}</span>
      <span className="why">
        {fresh ? side.why : ""}
        {fresh && side.needs != null ? `, needs ${pct(side.needs, 1)}` : ""}
      </span>
    </div>
  );
}

/** A light on each side of Polymarket's bitcoin rounds: is this a decent price to pay? */
export default function PriceLights() {
  const { answer, failed, now } = usePoll(api.bitcoinRounds);
  if (!answer) {
    return (
      <Panel title="Is the price decent?">
        <div className="chart-note">{failed ? "Polymarket is not answering." : "Reading prices."}</div>
      </Panel>
    );
  }
  const age = now - answer.at;
  // The server's clock, not this device's, decides when a round closes.
  const ahead = answer.read_at - answer.at;
  return (
    <Panel title="Is the price decent?">
      <div className="price-lights">
        {answer.rounds.map((round) => {
          const left = round.ends - (now + ahead);
          return (
            <section key={round.length} aria-label={`${NAMES[round.length]} round`}>
              <header>
                <strong>{NAMES[round.length]}</strong>
                <span className="left">{clock(left)} left</span>
              </header>
              <Side name="Up" side={round.up} state={{ left, age }} />
              <Side name="Down" side={round.down} state={{ left, age }} />
            </section>
          );
        })}
      </div>
      <div className="chart-note">
        Polymarket prices for a ${answer.stake} buy, read every second. Green means you are not
        overpaying. It does not say which side will win. The lights include the fee for buying
        right away, and "needs" is how often that side must win to break even. A limit order that waits pays no fee.
      </div>
    </Panel>
  );
}
