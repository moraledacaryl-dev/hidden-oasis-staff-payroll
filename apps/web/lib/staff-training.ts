export type TrainingLesson = {
  id: string; module: string; title: string; role: string; route: string;
  brief: string; steps: string[]; reminder: string; paths: string[]; final: boolean;
  question: { prompt: string; options: string[] } | null;
};
export type TrainingCheck = { label: string; passed: boolean };
export type TrainingExercise = {
  exercise_id: string; generation: number; lesson: TrainingLesson;
  learner: { name: string; path: string };
  draft: { note: string; answer: number | null; assisted: boolean };
  last_attempt: { passed: number; checks: TrainingCheck[]; created_at: string } | null;
};
export type TrainingReport = {
  learner: string; path: string; path_name: string; required: number; passed: number;
  trainer_signed_off: boolean; digest: string; notice: string;
  lessons: { id: string; title: string; final: boolean; passed: number; attempts: number; assisted?: number }[];
  reviews: { trainer: string; decision: string; note: string; created_at: string }[];
};
export async function trainingRequest<T>(action: string, body?: unknown, extraHeaders?: Record<string, string>): Promise<T> {
  const response = await fetch(`/api/training/${action}`, {
    method: body === undefined ? "GET" : "POST", cache: "no-store",
    headers: { "Content-Type": "application/json", ...extraHeaders },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Training is unavailable. Reopen the training app and try again.");
  return data as T;
}
export function downloadTrainingReport(report: TrainingReport) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url; a.download = `Staff-training-${report.learner.replace(/[^a-z0-9-]/gi, "-")}.json`;
  a.click(); URL.revokeObjectURL(url);
}
