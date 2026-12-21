import { Link } from "react-router-dom";
import type { Summary } from "@/api/types";
import { ago, duration } from "@/lib/format";
import { modeSearch, useMode } from "@/lib/mode";

const STALE_CYCLE_S = 10 * 60;

type Tone = "ok" | "warning" | "critical";

interface StatusModel {
  tone: Tone;
  label: string;
  heading: string;
  copy: string;
  link?: { to: string; label: string };
}

function statusFor(summary: Summary): StatusModel {
  const cycle = summary.last_cycle;
  if (!cycle) {
    return {
      tone: "warning",
      label: "Waiting for data",
      heading: "No engine cycle recorded yet.",
      copy: "This view fills in once the engine finishes its first cycle in this mode.",
    };
  }
  if (cycle.halted) {
    return {
      tone: "critical",
      label: "Engine halted",
      heading: "Cycles are halted.",
      copy: cycle.errors.length
        ? cycle.errors.slice(0, 3).join(" · ")
        : "The last cycle stopped before finishing. Check System for details.",
      link: { to: "/system", label: "Open System" },
    };
  }
  if (cycle.errors.length) {
    return {
      tone: "warning",
      label: "Cycle errors",
      heading: "The last cycle reported an issue.",
      copy: cycle.errors.slice(0, 3).join(" · "),
      link: { to: "/system", label: "Open System" },
    };
  }
  if (cycle.strategy === "consensus") {
    // Consensus follows strong market favourites, so the model-vs-market skill
    // gate does not apply; its brake and loss limit surface as cycle errors.
    return {
      tone: "ok",
      label: "Entries active",
      heading: "Consensus strategy.",
      copy: "Entries follow strong market favourites the model confirms; the skill gate does not apply.",
      link: { to: "/strategy", label: "Open Strategy" },
    };
  }
  const skill = cycle.skill;
  if (skill && skill.min_n !== 0 && !skill.allows_entries) {
    const losses =
      skill.model_loss !== null && skill.market_loss !== null
        ? `Log loss ${skill.model_loss.toFixed(3)} vs ${skill.market_loss.toFixed(3)} over ${skill.n}/${skill.min_n} predictions and ${skill.events}/${skill.min_events} events.`
        : `Not enough resolved predictions yet (${skill.n}/${skill.min_n} predictions, ${skill.events}/${skill.min_events} events).`;
    const behind =
      skill.model_loss !== null && skill.market_loss !== null && skill.model_loss >= skill.market_loss;
    return {
      tone: "warning",
      label: "Entries paused",
      heading: behind ? "The model is behind the market." : "The model has not proven itself yet.",
      copy: `${losses} Open positions are still managed; no new entries until the edge returns.`,
      link: { to: "/strategy", label: "Why paused?" },
    };
  }
  if ((cycle.age_s ?? 0) > STALE_CYCLE_S) {
    return {
      tone: "warning",
      label: "Stale data",
      heading: "The engine has not reported recently.",
      copy: `The last cycle ran ${ago(cycle.age_s)}. Data may be out of date until it refreshes.`,
      link: { to: "/system", label: "Open System" },
    };
  }
  if (skill && skill.min_n === 0) {
    return {
      tone: "ok",
      label: "Entries active",
      heading: "Skill gate is off.",
      copy: "Entries follow the other gates; the model is not compared with the market.",
    };
  }
  if (skill && skill.model_loss !== null && skill.market_loss !== null) {
    return {
      tone: "ok",
      label: "Entries active",
      heading: "Model ahead of market.",
      copy: `Log loss ${skill.model_loss.toFixed(3)} vs ${skill.market_loss.toFixed(3)} over ${skill.n}/${skill.min_n} predictions and ${skill.events}/${skill.min_events} events.`,
    };
  }
  return {
    tone: "ok",
    label: "Entries active",
    heading: "Engine running.",
    copy: "The model-vs-market check has not been recorded yet.",
  };
}

/** Top-of-page engine state: persists the one thing an operator needs to know now. */
export function StatusBanner({ summary }: { summary: Summary }) {
  const mode = useMode();
  const status = statusFor(summary);
  const cycle = summary.last_cycle;
  const link = status.link
    ? { ...status.link, to: `${status.link.to}${modeSearch(mode)}` }
    : undefined;
  return (
    <section className={`today-status ${status.tone}`} role={status.tone === "ok" ? undefined : "status"}>
      <div className="status-icon" aria-hidden="true">
        {status.tone === "ok" ? (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M5 12.5l4.2 4.2L19 7" />
          </svg>
        ) : (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round">
            <path d="M12 7v6" />
            <circle cx="12" cy="17" r="1" fill="currentColor" stroke="none" />
          </svg>
        )}
      </div>
      <div className="status-body">
        <div className="status-label">{status.label}</div>
        <div className="status-heading">{status.heading}</div>
        <div className="status-copy">{status.copy}</div>
      </div>
      <div className="status-side">
        {cycle ? (
          <span className="status-meta mono">
            #{cycle.cycle_id} · {duration(cycle.duration_s)} · {ago(cycle.age_s)}
          </span>
        ) : null}
        {link ? (
          <Link className="status-link" to={link.to}>
            {link.label}
          </Link>
        ) : null}
      </div>
    </section>
  );
}
