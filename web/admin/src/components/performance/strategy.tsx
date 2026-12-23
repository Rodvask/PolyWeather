import type { ReactNode } from "react";
import type { ConfigChange, ConfigHistoryEntry, ConsensusRuleConfig, EngineConfigView, EnginePolicy } from "@/api/types";
import { Card, EmptyRow, Pill, ScrollTable } from "@/components/ui";
import { dt } from "@/lib/format";

/** The latest cycle config over the engine defaults: older cycles may lack newer keys. */
export type EffectiveConfig = EngineConfigView & { policy: EnginePolicy; consensus: ConsensusRuleConfig };

export function effectiveConfig(config: EngineConfigView | null, defaults: EngineConfigView): EffectiveConfig {
  return {
    ...defaults,
    ...(config ?? {}),
    policy: { ...(defaults.policy as EnginePolicy), ...(config?.policy ?? {}) },
    consensus: { ...(defaults.consensus as ConsensusRuleConfig), ...(config?.consensus ?? {}) },
  };
}

export function configValue(value: unknown): string {
  if (value === null || value === undefined) return "unset";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (Array.isArray(value)) return value.length ? value.join(", ") : "none";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export interface Step {
  title: string;
  copy: ReactNode;
  tone?: "accent" | "warn" | "up";
}

/** Numbered left-to-right flow that stacks on narrow screens. */
export function DecisionFlow({ steps }: { steps: Step[] }) {
  return (
    <ol className="decision-flow">
      {steps.map((step, index) => (
        <li key={step.title} className={`decision-step ${step.tone ?? "accent"}`}>
          <span className="decision-index" aria-hidden>
            {index + 1}
          </span>
          <div>
            <strong>{step.title}</strong>
            <p>{step.copy}</p>
          </div>
        </li>
      ))}
    </ol>
  );
}

export interface Rule {
  label: string;
  param: string;
  value: ReactNode;
  copy: ReactNode;
  /** Engine default, shown when the live value differs from it. */
  fallback?: ReactNode;
  differs?: boolean;
}

export function RuleCard({ title, sub, rules, footer }: { title: string; sub: string; rules: Rule[]; footer?: ReactNode }) {
  return (
    <Card title={title} sub={sub} className="rule-card">
      <dl className="rule-list">
        {rules.map((rule) => (
          <div key={rule.param} className="rule">
            <dt>
              <span>{rule.label}</span>
              <code>{rule.param}</code>
            </dt>
            <dd>
              <div className="rule-value">
                {rule.value}
                {rule.differs && rule.fallback !== undefined ? <span className="rule-default">default {rule.fallback}</span> : null}
              </div>
              <p>{rule.copy}</p>
            </dd>
          </div>
        ))}
      </dl>
      {footer ? <div className="rule-footer">{footer}</div> : null}
    </Card>
  );
}

function Change({ change }: { change: ConfigChange }) {
  return (
    <li className={`config-change ${change.kind}`}>
      <code>{change.key}</code>
      <span className="change-old">{change.kind === "added" ? "not recorded" : configValue(change.old)}</span>
      <span className="change-arrow" aria-label="to">
        →
      </span>
      <span className="change-new">{change.kind === "removed" ? "not recorded" : configValue(change.new)}</span>
    </li>
  );
}

export function ConfigHistory({ history }: { history: ConfigHistoryEntry[] }) {
  return (
    <Card
      title="Configuration history"
      sub="Each change of the recorded configuration between consecutive finished cycles, newest first. Times in UTC."
      flush
    >
      <ScrollTable short>
        <table className="data compact config-history">
          <thead>
            <tr>
              <th>When</th>
              <th className="num">Cycle</th>
              <th>Changes (old → new)</th>
            </tr>
          </thead>
          <tbody>
            {history.length ? (
              history.map((entry) => (
                <tr key={entry.cycle_id}>
                  <td className="mono muted">{dt(entry.at)}</td>
                  <td className="num mono">#{entry.cycle_id}</td>
                  <td className="changes-cell">
                    {entry.initial ? (
                      <Pill tone="info">First recorded configuration</Pill>
                    ) : (
                      <ul className="config-changes">
                        {entry.changes.map((change) => (
                          <Change key={change.key} change={change} />
                        ))}
                      </ul>
                    )}
                  </td>
                </tr>
              ))
            ) : (
              <EmptyRow colSpan={3} title="No configuration recorded" copy="The engine has not finished a cycle in this mode." />
            )}
          </tbody>
        </table>
      </ScrollTable>
    </Card>
  );
}
