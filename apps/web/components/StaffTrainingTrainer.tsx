"use client";
import Link from "next/link";
import { useState } from "react";
import { downloadTrainingReport, trainingRequest, type TrainingReport } from "@/lib/staff-training";
type LearnerReport = TrainingReport & { id: string };

export function StaffTrainingTrainer() {
  const [key, setKey] = useState("");
  const [reports, setReports] = useState<LearnerReport[]>([]);
  const [selected, setSelected] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const report = reports.find(r => r.id === selected);
  async function load(event?: React.FormEvent) {
    event?.preventDefault(); setBusy(true); setMessage("");
    try { const data = await trainingRequest<{ learners: LearnerReport[] }>("trainer", undefined, { "X-Training-Key": key }); setReports(data.learners); if (!selected) setSelected(data.learners[0]?.id || ""); }
    catch (e) { setMessage((e as Error).message); } finally { setBusy(false); }
  }
  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setMessage("");
    const form = new FormData(event.currentTarget);
    try {
      await trainingRequest("review", { learner_id: selected, trainer_key: key, trainer: form.get("trainer"), decision: form.get("decision"), note: form.get("note") });
      await load(); setMessage("Trainer review saved with this progress evidence.");
    } catch (e) { setMessage((e as Error).message); } finally { setBusy(false); }
  }
  async function resetPin(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setMessage("");
    const form = new FormData(event.currentTarget);
    const element = event.currentTarget;
    try {
      const result = await trainingRequest<{ message: string }>("reset-pin", { learner_id: selected, trainer_key: key, trainer: form.get("trainer"), note: form.get("note"), pin: form.get("pin") });
      element.reset(); setMessage(result.message);
    } catch (e) { setMessage((e as Error).message); } finally { setBusy(false); }
  }
  return <main className="tr-home tr-trainer"><header className="tr-home-head"><Link href="/training">← Training home</Link><span className="tr-eyebrow">Trainer workspace</span></header><h1>Review practice.<br /><em>Confirm readiness.</em></h1><p>Read the saved evidence, observe the learner’s independent task, and record the next step.</p>
    <form className="tr-panel tr-form" onSubmit={load}><h2>Open trainer records</h2><p>The trainer key is in the training data folder, in the file named <code>trainer-key</code>. Follow the Trainer guide included with the app. It is separate from a learner’s PIN.</p><label>Trainer key<input type="password" value={key} onChange={e => setKey(e.target.value)} required autoComplete="off" /></label><button className="tr-primary" disabled={busy}>{busy ? "Opening…" : "Open review records"}</button></form>
    {message ? <p className="tr-alert" role="status">{message}</p> : null}
    {reports.length ? <section className="tr-panel"><label className="tr-form">Learner<select value={selected} onChange={e => { setSelected(e.target.value); setMessage(""); }}>{reports.map(r => <option key={r.id} value={r.id}>{r.learner} · {r.path_name}</option>)}</select></label>
      {report ? <><h2>{report.learner} · {report.path_name}</h2><p>{report.passed} / {report.required} passed · {report.trainer_signed_off ? "Sign-off current" : "Review needed"}</p><ul className="tr-checks">{report.lessons.map(l => <li key={l.id} data-passed={Boolean(l.passed)}><span>{l.passed ? "✓" : "○"}</span><div>{l.title}<small>{l.attempts} checks recorded{l.assisted ? " · Help was used in this lesson’s history" : ""}</small></div></li>)}</ul><button className="tr-secondary" onClick={() => downloadTrainingReport(report)}>Download full evidence</button>
        <form className="tr-form" onSubmit={save}><h3>Your observation and decision</h3><p className="tr-small">Sign-off requires all assigned lessons and a passed independent check without help. Observe the learner and compare their saved records before signing.</p><label>Trainer name<input name="trainer" minLength={2} maxLength={80} required /></label><label>Decision<select name="decision"><option>More practice needed</option><option>Ready for supervised work</option></select></label><label>Feedback and observed evidence<textarea name="note" minLength={10} maxLength={2000} rows={4} required /></label><button className="tr-primary" disabled={busy}>Save trainer review</button></form>
        {report.reviews.map((r, i) => <blockquote key={i}><strong>{r.decision}</strong><p>{r.note}</p><small>{r.trainer} · {new Date(r.created_at).toLocaleString()}</small></blockquote>)}
        <details><summary>Recover a forgotten learner PIN</summary><form className="tr-form" onSubmit={resetPin}><p>Confirm the learner’s identity. This signs out their old sessions and keeps all saved practice and evidence.</p><label>Trainer name<input name="trainer" minLength={2} maxLength={80} required /></label><label>Reason<input name="note" minLength={10} maxLength={2000} required /></label><label>New training PIN<input name="pin" type="password" inputMode="numeric" minLength={6} maxLength={64} pattern="[0-9]{6,64}" autoComplete="new-password" required /></label><button className="tr-secondary" disabled={busy}>Reset PIN and keep saved work</button></form></details>
      </> : null}
    </section> : null}
  </main>;
}
