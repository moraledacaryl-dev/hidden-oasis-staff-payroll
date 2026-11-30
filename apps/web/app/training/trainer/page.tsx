import { notFound } from "next/navigation";
import { StaffTrainingTrainer } from "@/components/StaffTrainingTrainer";
export default function TrainerPage() {
  if (process.env.NEXT_PUBLIC_STAFF_TRAINING !== "1" || process.env.STAFF_PAYROLL_TRAINING !== "1") notFound();
  return <StaffTrainingTrainer />;
}
