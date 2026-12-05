"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { BookOpen, CheckCircle2, ChevronDown, House, X } from "lucide-react";
import { trainingRequest, type TrainingCheck, type TrainingExercise } from "@/lib/staff-training";

export function StaffTrainingCoach() {
  const pathname = usePathname();
  const home = pathname.startsWith("/training");
  const [exercise, setExercise] = useState<TrainingExercise | null>(null);
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [answer, setAnswer] = useState<number | null>(null);
  const [assisted, setAssisted] = useState(false);
  const [checks, setChecks] = useState<TrainingCheck[]>([]);
  const [message, setMessage] = useState("");
  const [saved, setSaved] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmRestart, setConfirmRestart] = useState(false);
  const [guideStep, setGuideStep] = useState(0);
  const toggle = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (home) return;
    let live = true;
    void trainingRequest<TrainingExercise>("current").then(data => {
      if (!live) return;
      setExercise(data); setNote(data.draft.note); setAnswer(data.draft.answer);
      try { const savedStep = Number(localStorage.getItem(`staff-training-guide:${data.exercise_id}`)); setGuideStep(Number.isSafeInteger(savedStep) && savedStep >= 0 ? Math.min(savedStep, Math.max(0, data.lesson.steps.length - 1)) : 0); } catch { setGuideStep(0); }
      setAssisted(Boolean(data.draft.assisted)); setChecks(data.last_attempt?.checks || []);
      setOpen(sessionStorage.getItem("staff-training-coach-open") === "1");
    }).catch(e => { if (live) setMessage(e.message); });
    return () => { live = false; };
  }, [home]);
  useEffect(() => {
    if (!exercise || home) return;
    setSaved("Saving draft…");
    const timer = setTimeout(() => {
      void trainingRequest("draft", { exercise_id: exercise.exercise_id, note, answer, assisted })
        .then(() => setSaved("Draft saved on this computer"))
        .catch(e => setSaved(`Draft not saved: ${e.message}`));
    }, 650);
    const leave = () => { navigator.sendBeacon("/api/training/draft", JSON.stringify({ exercise_id: exercise.exercise_id, note, answer, assisted })); };
    window.addEventListener("pagehide", leave);
    return () => { clearTimeout(timer); window.removeEventListener("pagehide", leave); };
  }, [exercise, home, note, answer, assisted]);
  function show(value: boolean) {
    setOpen(value); sessionStorage.setItem("staff-training-coach-open", value ? "1" : "0");
    if (!value) toggle.current?.focus();
  }
  function moveStep(value: number) {
    if (!exercise) return;
    const next = Math.max(0, Math.min(value, exercise.lesson.steps.length - 1));
    setGuideStep(next);
    try { localStorage.setItem(`staff-training-guide:${exercise.exercise_id}`, String(next)); } catch { /* The lesson remains usable if browser storage is unavailable. */ }
  }
  async function check() {
    if (!exercise) return;
    setBusy(true); setMessage("");
    try {
      const result = await trainingRequest<{ checks: TrainingCheck[]; message: string }>("check", { exercise_id: exercise.exercise_id, note, answer, assisted });
      setChecks(result.checks); setMessage(result.message);
    } catch (e) { setMessage((e as Error).message); } finally { setBusy(false); }
  }
  async function restart() {
    if (!exercise) return;
    setBusy(true);
    try {
      const next = await trainingRequest<TrainingExercise>("start", { lesson_id: exercise.lesson.id, restart: true });
      sessionStorage.setItem("staff-training-coach-open", "1");
      window.location.assign(next.lesson.route);
    } catch (e) { setMessage((e as Error).message); setBusy(false); }
  }
  return <>
    <div className="tr-safety-banner"><span><strong>PRACTICE ONLY</strong><span className="tr-banner-copy"> Fictional staff · Saved on this computer</span></span><Link href="/training"><House size={15} />Training home</Link></div>
    {!home ? <>
      <button ref={toggle} type="button" className="tr-coach-toggle" aria-expanded={open} aria-controls="staff-training-coach" onClick={() => show(!open)}><BookOpen size={18} />{exercise ? "Your lesson" : "Open training"}{open ? <ChevronDown size={16} /> : null}</button>
      {open ? <aside id="staff-training-coach" className="tr-coach" aria-label="Lesson coach" onKeyDown={e => { if (e.key === "Escape") show(false); }}>
        <header><span className="tr-eyebrow">{exercise?.lesson.final ? "Independent check" : "Lesson coach"}</span><button type="button" onClick={() => show(false)} aria-label="Minimize lesson coach"><X size={19} /></button></header>
        {exercise ? <><span className="tr-small">{exercise.learner.name} · Case {exercise.generation}</span><h2>{exercise.lesson.title}</h2><p className="tr-assignment">{exercise.lesson.brief}</p>
          <p className="tr-small">Practice account: {exercise.lesson.role === "staff" ? "Mara Santos" : `Training ${exercise.lesson.role === "supervisor" ? "Manager" : exercise.lesson.role === "payroll" ? "Payroll" : "Owner"}`}</p>
          {exercise.lesson.reminder ? <p className="tr-reminder">{exercise.lesson.reminder}</p> : null}
          {exercise.lesson.steps.length ? <section className="tr-step-guide" aria-label="Guided steps"><span className="tr-eyebrow">Step {guideStep + 1} of {exercise.lesson.steps.length}</span><p>{exercise.lesson.steps[guideStep]}</p><div><button type="button" className="tr-secondary" disabled={guideStep === 0} onClick={() => moveStep(guideStep - 1)}>Back</button><button type="button" className="tr-secondary" disabled={guideStep === exercise.lesson.steps.length - 1} onClick={() => moveStep(guideStep + 1)}>Next step</button></div><details><summary>Show all steps</summary><ol>{exercise.lesson.steps.map(step => <li key={step}>{step}</li>)}</ol></details><p className="tr-small">The steps guide your practice. Check my saved work verifies the records you save.</p></section> : <p className="tr-reminder">Do this task without guided steps. If you need help, record that below and use a fresh case for your next independent attempt.</p>}
          <a className="tr-text-link" href={exercise.lesson.route}>Open assigned screen →</a>
          {exercise.lesson.question ? <fieldset className="tr-question"><legend>{exercise.lesson.question.prompt}</legend>{exercise.lesson.question.options.map((option, i) => <label key={option}><input type="radio" name="training-answer" checked={answer === i} onChange={() => { setAnswer(i); setChecks([]); }} />{option}</label>)}</fieldset> : null}
          <details className="tr-trainer-note"><summary>Leave a note for your trainer</summary><label className="tr-note">Your note for the trainer<textarea value={note} maxLength={2000} rows={3} onChange={e => setNote(e.target.value)} placeholder="What did you check? Where did you need help?" /></label></details>
          <label className="tr-help-check"><input type="checkbox" checked={assisted} onChange={e => setAssisted(assisted || e.target.checked)} />{assisted ? "Help recorded for this case. Use a fresh case for an independent attempt." : "I used help from a person or another guide"}</label>
          <span className="tr-save-state" role="status">{saved}</span>
          <button className="tr-primary" type="button" disabled={busy} onClick={() => void check()}>{busy ? "Checking…" : exercise.lesson.question ? "Check my answer" : "Check my saved work"}<CheckCircle2 size={17} /></button>
          {message ? <p className="tr-result" role="status">{message}</p> : null}
          {checks.length ? <ul className="tr-checks">{checks.map((c, i) => <li key={i} data-passed={c.passed}><span>{c.passed ? "✓" : "○"}</span>{c.label}</li>)}</ul> : null}
          <Link className="tr-secondary" href="/training">Back to lessons</Link>
          {confirmRestart ? <div className="tr-reminder"><p>Open a fresh case? Your earlier work and attempts stay saved. The new case starts with its original records.</p><button className="tr-secondary" disabled={busy} onClick={() => void restart()}>Start fresh case</button><button className="tr-text-link" onClick={() => setConfirmRestart(false)}>Keep current case</button></div> : <button className="tr-text-link" onClick={() => setConfirmRestart(true)}>Try a fresh case</button>}
        </> : <p role="status">{message || "Opening your lesson…"} <Link href="/training">Choose a lesson</Link></p>}
      </aside> : null}
    </> : null}
  </>;
}
