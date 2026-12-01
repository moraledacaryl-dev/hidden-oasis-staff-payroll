import type { Metadata } from "next";
import { SidebarScrollMemory } from "@/components/SidebarScrollMemory";
import { ViewportScrollRecovery } from "@/components/ViewportScrollRecovery";
import { StaffTrainingCoach } from "@/components/StaffTrainingCoach";
import "./training.css";
import "./globals.css";
import "./cash-advance-editor.css";
import "./auth.css";
import "./print-payslips.css";
import "./responsive-quality.css";
import "./cutoff-review.css";
import "./pass1-theme.css";
import "./prototype-foundation.css";
import "./pass1-surfaces.css";
import "./schedule-drawer.css";
import "./schedule-ux-fixes.css";
import "./core-operations.css";
import "./pass3-people.css";
import "./payroll-workflow.css";
import "./payroll-run-pass4.css";
import "./pass5-system.css";
import "./staff-portal.css";
import "./pass7-integration.css";
import "./responsive-grid-track.css";
import "./p2-mobile-records.css";
import "./payroll/runs/[id]/payroll-review-hierarchy.css";
import "./ui-audit-fixes.css";
import "./payroll-employee-lines.css";
import "./mobile-refinement.css";
import "./staff-identity.css";

export const metadata: Metadata = {
  title: process.env.NEXT_PUBLIC_STAFF_TRAINING === "1" ? "Hidden Oasis Staff Training" : "Hidden Oasis Staff Payroll",
  description: "Hidden Oasis staff and payroll system.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className={process.env.NEXT_PUBLIC_STAFF_TRAINING === "1" ? "staff-training" : undefined}><SidebarScrollMemory /><ViewportScrollRecovery />{process.env.NEXT_PUBLIC_STAFF_TRAINING === "1" ? <StaffTrainingCoach /> : null}{children}</body>
    </html>
  );
}
