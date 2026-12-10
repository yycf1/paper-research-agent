import type { Paper } from "../api";
import { paperReadiness } from "../paperScope";

export default function ScopeHealth({ selected }: { selected?: (Paper | undefined)[] }) {
  if (!selected?.length || selected.some(paper => !paper)) return null;
  const counts = new Map<string, number>();
  for (const paper of selected) {
    if (!paper) continue;
    const label = paperReadiness(paper);
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  const text = [...counts].map(([label, count]) => selected.length === 1 ? label : `${count} 篇${label}`).join(" · ");
  return <p className="hint composer-notice">{text}</p>;
}
