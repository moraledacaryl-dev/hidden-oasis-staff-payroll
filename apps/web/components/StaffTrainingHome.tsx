"use client";
import RestartTraining from "@/app/training/RestartTraining";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { BookOpen, Check, ChevronRight, GraduationCap, ShieldCheck, Users } from "lucide-react";
import { downloadTrainingReport, trainingRequest, type TrainingExercise, type TrainingLesson, type TrainingReport } from "@/lib/staff-training";

type Catalogue = { version: string; paths: Record<string, string>; lessons: TrainingLesson[];
  learner: { name: string; path: string } | null; progress: Record<string, { passed: number; attempts: number }> };

export function StaffTrainingHome() {
  const [data, setData] = useState<Catalogue | null>(null);
  const [report, setReport] = useState<TrainingReport | null>(null);
  const [mode, setMode] = useState("create");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [module, setModule] = useState("All lessons");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [currentLessonId, setCurrentLessonId] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    const next = await trainingRequest<Catalogue>("catalogue");
    setData(next);
    setReport(next.learner ? await trainingRequest<TrainingReport>("report") : null);
    const current = next.learner ? await trainingRequest<TrainingExercise>("current").catch(() => null) : null;
    setCurrentLessonId(current?.lesson.id || null);
  }, []);
  useEffect(() => { void refresh().catch(e => setError(e.message)); }, [refresh]);

  async function signIn(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError(""); setBusy("profile");
    const form = new FormData(event.currentTarget);
    try {
      await trainingRequest("profile", { name: form.get("name"), pin: form.get("pin"), path: form.get("path") || "staff", create: mode === "create" });
      await refresh();
    } catch (e) { setError((e as Error).message); } finally { setBusy(""); }
  }
  async function start(id: string) {
    setBusy(id); setError("");
    try {
      const next = await trainingRequest<TrainingExercise>("start", { lesson_id: id });
      sessionStorage.setItem("staff-training-coach-open", "1");
      window.location.assign(next.lesson.route);
    } catch (e) { setError((e as Error).message); setBusy(""); }
  }
  const lessons = data?.lessons.filter(l => data.learner && l.paths.includes(data.learner.path)) || [];
  const modules = Array.from(new Set(lessons.map(l => l.module)));
  const nextLesson = lessons.find(l => l.id === currentLessonId && !data?.progress[l.id]?.passed) || lessons.find(l => !l.final && !data?.progress[l.id]?.passed && data?.progress[l.id]?.attempts) || lessons.find(l => !data?.progress[l.id]?.passed && (!l.final || lessons.filter(row => !row.final).every(row => data?.progress[row.id]?.passed)));
  const matches = (l: TrainingLesson) => `${l.title} ${l.brief} ${l.module}`.toLowerCase().includes(search.trim().toLowerCase()) && (statusFilter === "all" || (statusFilter === "passed" ? Boolean(data?.progress[l.id]?.passed) : !data?.progress[l.id]?.passed));
  const prerequisitesPassed = lessons.filter(l => !l.final).every(l => data?.progress[l.id]?.passed);

  return <main className="tr-home">
    <header className="tr-home-head"><div className="tr-brand"><span>HO</span><div><strong>Hidden Oasis</strong><small>Staff &amp; Payroll Training</small></div></div><Link href="/training/trainer" className="tr-text-link"><ShieldCheck size={16} />Trainer review</Link></header>
    {data?.learner ? <section className="tr-resume-hero"><span className="tr-eyebrow">Practice. Check. Keep learning.</span><h1>Your next useful skill.</h1></section> : <section className="tr-hero"><div><span className="tr-eyebrow">Learn it here. Practice with confidence.</span><h1>Your people.<br />Your next shift.<br /><em>A better handover.</em></h1><p>Work through the real Staff &amp; Payroll screens with fictional people, saved practice, and guidance at every step.</p></div><div className="tr-hero-note"><GraduationCap size={34} /><h2>Practice before live work</h2><p>Choose your role. Learn the workflow. Check the records you saved. Finish with an independent task and a trainer review.</p><span>Offline · Fictional records · Saved on this computer</span></div></section>}
    {error ? <div className="tr-alert" role="alert">{error}<button type="button" className="tr-text-link" onClick={() => void refresh().catch(e => setError(e.message))}>Try again</button></div> : null}
    {!data ? <p role="status">Opening training…</p> : !data.learner ? <section className="tr-welcome-grid">
      <div className="tr-panel"><h2>Open your learner profile</h2><p>Use a training name and a PIN of six or more digits. Keep the PIN so you can resume on this computer.</p><div className="tr-tabs"><button type="button" aria-pressed={mode === "create"} onClick={() => setMode("create")}>New learner</button><button type="button" aria-pressed={mode === "resume"} onClick={() => setMode("resume")}>Resume learning</button></div>
        <form onSubmit={signIn} className="tr-form"><label>Learner name<input name="name" autoComplete="username" minLength={2} maxLength={60} required /></label><label>Training PIN<input name="pin" type="password" inputMode="numeric" pattern="[0-9]{6,64}" minLength={6} maxLength={64} autoComplete={mode === "create" ? "new-password" : "current-password"} required /></label>
          {mode === "create" ? <label>Your role path<select name="path">{Object.entries(data.paths).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></label> : null}
          <button className="tr-primary" disabled={Boolean(busy)}>{busy ? "Opening…" : mode === "create" ? "Create training profile" : "Resume saved work"}<ChevronRight size={17} /></button>
        </form>
      </div><div className="tr-welcome-copy"><Users size={25} /><h2>One course. Four role paths.</h2><p><strong>Employee</strong> — published shifts, change requests, leave, and payslips.</p><p><strong>General Manager</strong> — schedule coverage, actual time, attendance decisions, and HR handovers.</p><p><strong>HR &amp; payroll</strong> — employee records, cash requests, draft payroll, and benefits checks.</p><p><strong>Owner</strong> — oversight, approvals, and confirmed payments.</p><p className="tr-small">Use your training profile here. Your live Staff account is separate.</p></div>
    </section> : <div className="tr-learning-content">
      {nextLesson ? <section className="tr-next"><div><span className="tr-eyebrow">Your next step</span><h2>{nextLesson.title}</h2><p>{(currentLessonId === nextLesson.id || data.progress[nextLesson.id]) ? "Your saved practice is ready to continue." : "Learn the task, practise it, then check your saved work."}</p></div><button className="tr-primary" disabled={Boolean(busy)} onClick={() => void start(nextLesson.id)}>{(currentLessonId === nextLesson.id || data.progress[nextLesson.id]) ? "Resume lesson" : "Start next lesson"}</button></section> : <section className="tr-next"><div><h2>Your lessons are passed.</h2><p>{report?.trainer_signed_off ? "Trainer sign-off recorded. You can revisit any lesson below." : "Ask your trainer to review your independent check and progress report."}</p></div></section>}
      <div className="tr-course-layout">
      <aside className="tr-course-sidebar"><section className="tr-panel"><span className="tr-eyebrow">Your learning path</span><h2>{data.learner.name}</h2><p>{data.paths[data.learner.path]}</p><div className="tr-progress"><span style={{ width: `${report ? report.passed / report.required * 100 : 0}%` }} /></div><strong>{report?.passed || 0} of {report?.required || lessons.length} lessons passed</strong><p className="tr-small">{report?.trainer_signed_off ? "Trainer sign-off recorded for this evidence." : "Trainer review follows your independent check."}</p><nav aria-label="Lesson modules"><button aria-current={module === "All lessons" ? "page" : undefined} onClick={() => setModule("All lessons")}>All lessons</button>{modules.map(m => <button key={m} aria-current={module === m ? "page" : undefined} onClick={() => setModule(m)}>{m}<small>{lessons.filter(l => l.module === m && data.progress[l.id]?.passed).length} / {lessons.filter(l => l.module === m).length} passed</small></button>)}</nav>
        <button className="tr-secondary" disabled={!report} onClick={() => report && downloadTrainingReport(report)}>Download progress report</button><RestartTraining name={data.learner.name} onRestart={async () => { const result = await trainingRequest<{exercise_ids:string[]}>("restart", {confirmation:"RESTART"}); for (const id of result.exercise_ids) localStorage.removeItem(`staff-training-guide:${id}`); sessionStorage.removeItem("staff-training-coach-open"); }}/><button className="tr-text-link" onClick={() => void trainingRequest("logout", {}).then(refresh).catch(e => setError(e.message))}>Switch learner</button>
      </section></aside>
      <section className="tr-lessons"><header><span className="tr-eyebrow">Your next useful skill</span><h2>{module}</h2><p>Every lesson keeps its own practice records. Resume anytime, or start a fresh case from the lesson coach.</p></header>
        <div className="tr-lesson-filters"><label>Find a lesson<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search schedule, leave, payroll…" /></label><label>Show lessons<select aria-label="Show lessons" value={statusFilter} onChange={e => setStatusFilter(e.target.value)}><option value="all">All statuses</option><option value="remaining">Still to finish</option><option value="passed">Passed</option></select></label></div>
        <p className="tr-small" role="status">{lessons.filter(l => (module === "All lessons" || l.module === module) && matches(l)).length} matching lessons</p>
        {!lessons.some(l => (module === "All lessons" || l.module === module) && matches(l)) ? <p>No matching lessons. Clear your search or choose another group.</p> : null}
        {modules.filter(m => (module === "All lessons" || module === m) && lessons.some(l => l.module === m && matches(l))).map(m => <section key={m} className="tr-module"><h3>{m}</h3>{lessons.filter(l => l.module === m && matches(l)).map(l => {
          const progress = data.progress[l.id];
          const locked = l.final && !prerequisitesPassed;
          return <article className={`tr-lesson ${progress?.passed ? "tr-passed" : ""}`} key={l.id}><span className="tr-lesson-icon">{progress?.passed ? <Check size={20} /> : <BookOpen size={19} />}</span><div><span className="tr-lesson-status">{progress?.passed ? "Passed" : (currentLessonId === l.id || progress) ? "In progress" : l.final ? "Independent check" : "Practice lesson"}</span><h4>{l.title}</h4><p>{locked ? "Finish your practice lessons to unlock this check." : l.final ? "Apply the workflow without guided steps. Tell your trainer if you need help." : `${l.question ? "A real work decision" : "Hands-on practice"} · Practice as ${data.paths[l.role]}`}</p></div><button className="tr-secondary" disabled={Boolean(busy) || locked} onClick={() => void start(l.id)}>{busy === l.id ? "Opening…" : (currentLessonId === l.id || progress) ? "Resume" : "Start"}<ChevronRight size={15} /></button></article>;
        })}</section>)}
        {report?.reviews.length ? <section className="tr-panel"><h3>Trainer feedback</h3>{report.reviews.map((r, i) => <div key={i}><strong>{r.decision}</strong><p>{r.note}</p><small>{r.trainer} · {new Date(r.created_at).toLocaleDateString()}</small></div>)}</section> : null}
      </section>
    </div></div>}
    <footer className="tr-home-footer">Course {data?.version || "2026.12.01.1"} · This course teaches app workflows using example figures. Your trainer confirms live policies and readiness.</footer>
  </main>;
}
