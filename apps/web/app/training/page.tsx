import { notFound } from "next/navigation";
import { StaffTrainingHome } from "@/components/StaffTrainingHome";

export default function TrainingPage() {
  if (process.env.NEXT_PUBLIC_STAFF_TRAINING !== "1" || process.env.STAFF_PAYROLL_TRAINING !== "1") notFound();
  return <StaffTrainingHome />;
}
