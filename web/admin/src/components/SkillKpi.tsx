import type { Skill } from "@/api/types";
import { Kpi } from "@/components/ui";

/** Model against market on resolved tradable predictions; only edge entries need the model ahead. */
export function SkillKpi({ skill, gates }: { skill: Skill | null | undefined; gates: boolean }) {
  if (!skill) return <Kpi className="kpi-wide" label="Model vs market" value="—" sub="not measured yet" />;
  if (gates && skill.min_n === 0) return <Kpi className="kpi-wide" label="Model vs market" value="Gate off" tone="warn" sub="entries ignore skill" />;
  const losses =
    skill.model_loss !== null && skill.market_loss !== null
      ? `loss ${skill.model_loss.toFixed(3)} vs ${skill.market_loss.toFixed(3)}`
      : "no resolved predictions";
  const behind =
    skill.model_loss !== null && skill.market_loss !== null && skill.model_loss >= skill.market_loss;
  return (
    <Kpi
      className="kpi-wide"
      label="Model vs market"
      value={skill.allows_entries ? "Ahead" : behind ? "Behind" : "Unproven"}
      tone={skill.allows_entries ? "up" : "warn"}
      sub={
        gates
          ? `${losses} · ${skill.n}/${skill.min_n} predictions · ${skill.events}/${skill.min_events} events`
          : `${losses} · ${skill.n} predictions · does not gate consensus`
      }
    />
  );
}
