"""Course content follows the current production screens, not a simulated UI.

Answers and verification rules stay on the API. Public content excludes them.
Dates are filled from each saved exercise so updates never move an old task.
"""
from __future__ import annotations

VERSION = "2026.12.21.1"
PATHS = {
    "staff": "Employee", "supervisor": "General Manager", "payroll": "HR & payroll", "owner": "Owner",
}


def task(id, module, title, role, route, brief, steps, rule, paths, *, final=False, reminder="", question=None):
    return dict(id=id, module=module, title=title, role=role, route=route, brief=brief,
                steps=steps, rule=rule, paths=paths, final=final, reminder=reminder, question=question)


ALL = [
    task("safe-practice", "Start here", "Know which app you are using", "staff", "/me",
         "You are learning with fictional people. A colleague asks you to use their real staff login here.",
         ["Look for the amber PRACTICE ONLY banner.", "Keep your real login, employee documents, and payroll files out of practice."],
         "decision", list(PATHS), reminder="Training never sends records to Operations, Accounting, or the live Staff app.",
         question={"prompt": "What should you do?", "options": ["Use only the fictional records and your training profile", "Enter the real login to make practice more realistic", "Import the current payroll file"], "answer": 0,
                   "why": "Use the training profile and fictional records. Real work belongs in the live app after trainer sign-off."}),
    task("roles", "Start here", "Send the issue to the right person", "staff", "/me",
         "Your published shift is wrong and you also have a question about your pay.",
         ["Employees request changes; the General Manager reviews attendance and coverage.", "Payroll prepares payroll. The Owner reviews approval and payment."],
         "decision", list(PATHS), question={"prompt": "Which handover is appropriate?", "options": ["Change your own payroll amount", "Send the shift issue through a request and the pay question to payroll", "Ask another employee for their password"], "answer": 1,
         "why": "A request keeps the schedule change traceable. Payroll investigates the pay issue, and approval remains separate."}),
    task("add-person", "People & HR", "Create a fictional employee", "owner", "/staff/manage?add=1",
         "Add Nia Mendoza with code TRN-NEW, department Housekeeping, position Room Attendant, Hourly employment, and hourly rate ₱110. Keep the record Active.",
         ["Choose Add employee.", "Enter the name and unique employee code exactly as assigned.", "Set department, position, employment type, rate, and Active status.", "Save, then find Nia in the staff list."],
         "add_person", ["owner", "payroll"], reminder="Check employee identity before entering rates. All amounts in this course are fictional examples."),
    task("update-person", "People & HR", "Correct an employee rate", "owner", "/staff/manage",
         "Mara Santos (TRN-101) has an authorized example rate correction from ₱125 to ₱130 per hour. Change only Mara’s rate.",
         ["Find Mara Santos by employee code.", "Open Edit and set hourly rate to 130.", "Save and reopen the employee to check the result."],
         "update_person", ["owner", "payroll"]),
    task("hr-note", "People & HR", "Record a useful HR note", "supervisor", "/hr",
         "Record a Memo for Mara Santos dated {today}, subject Training handover. In the details include both orientation and front desk. Use Issued status.",
         ["Expand Add HR record if needed.", "Select Mara, Memo, and the assigned date.", "Enter the subject and a clear note, then save."],
         "hr_note", ["owner", "supervisor", "payroll"], reminder="Record facts and an actionable handover. Avoid unnecessary personal details."),
    task("schedule-add", "Schedules", "Add a shift on the selected phone date", "supervisor", "/schedule?week_start={week}&day={wed}",
         "On Wednesday {wed}, add Leo Cruz (TRN-102), 09:00–18:00, 60-minute unpaid break, Housekeeping, Housekeeper role. Save the planned shift and leave the week unpublished.",
         ["On a phone, check the selected Wednesday date above the employee cards.", "Choose Add shift. Confirm the editor date is Wednesday.", "Select Leo and enter the assigned hours, break, department, and position.", "Save. Confirm the card remains on Wednesday; reload and check the same date."],
         "schedule_add", ["owner", "supervisor"], reminder="The phone date stays selected after saving or refreshing. Always read the date in the editor."),
    task("schedule-edit", "Schedules", "Change hours without moving the date", "supervisor", "/schedule?week_start={week}&day={wed}",
         "Mara’s Wednesday {wed} shift is 08:00–17:00. Change it to 10:00–19:00 with the same 60-minute break. Keep Wednesday and leave the week unpublished.",
         ["Select Wednesday and open Mara’s shift.", "Change start and end times, keeping the same employee and date.", "Save and check the Wednesday card again."],
         "schedule_edit", ["owner", "supervisor"]),
    task("schedule-publish", "Schedules", "Publish the checked week", "supervisor", "/schedule?week_start={week}&day={wed}",
         "Check Mara’s Wednesday {wed} 08:00–17:00 planned shift, then publish the week starting {week} with note Training coverage checked.",
         ["Check the date, employee, hours, and break on the draft.", "Expand Week tools on a phone.", "Use the publication controls and enter the assigned note.", "Confirm the week is Published."],
         "publish", ["owner", "supervisor"], reminder="Employees see the published copy. Later draft edits need a new publication to reach employees."),
    task("rest-day", "Schedules", "Mark a rest day", "supervisor", "/schedule?week_start={week}&day={sun}",
         "Leo Cruz has no shift on Sunday {sun}. Mark Sunday as Leo’s Rest Day and save the day status.",
         ["Select Sunday, then Leo’s day entry.", "Choose Rest Day in the day status controls.", "Save and confirm the rest-day marker."],
         "rest_day", ["owner", "supervisor"]),
    task("actual-hours", "Attendance", "Record actual time", "supervisor", "/schedule?week_start={past_week}&day={past_day}",
         "For Mara’s shift on {past_day}, record actual in 08:10 and actual out 17:00. Keep the scheduled shift at 08:00–17:00 and do not approve overtime.",
         ["Open Mara’s assigned day and find Actual time.", "Record the observed in and out times.", "Save actual time; keep planned times unchanged."],
         "actual", ["owner", "supervisor"], reminder="Planned hours and actual punches are different records. Never invent a missing punch."),
    task("review-attendance", "Attendance", "Return an incomplete log for correction", "supervisor", "/attendance/review?start={past_week}&end={past_end}",
         "Mara’s log on {past_day} is missing its clock-out. Mark Needs Correction with reason Missing clock-out; confirm with employee. Approve 0 overtime hours.",
         ["Find Mara’s incomplete log in Attendance review.", "Choose Needs Correction and enter the assigned reason.", "Keep approved overtime at 0 and save the decision."],
         "review_attendance", ["owner", "supervisor"]),
    task("overtime", "Attendance", "Handle overtime evidence", "supervisor", "/attendance/review?start={past_week}&end={past_end}",
         "The system detects extra hours, but the reason and manager authorization are missing.",
         ["Detection shows a possible exception; it is not approval.", "Check actual punches, operational evidence, and the authorized decision before payroll."],
         "decision", ["owner", "supervisor", "payroll"], question={"prompt": "What should happen next?", "options": ["Approve every detected hour automatically", "Replace the actual out time with the scheduled time", "Ask for evidence and a manager decision; do not auto-approve"], "answer": 2,
         "why": "Preserve the actual record and route the exception for an evidenced decision. Detection alone is insufficient."}),
    task("acknowledge", "My workspace", "Acknowledge your published schedule", "staff", "/me#my-schedule",
         "You are practicing as Mara. Read your published week starting {week}, then acknowledge that schedule.",
         ["Open My schedule.", "Check the published week and shift dates.", "Use the acknowledge control for that week."],
         "ack", ["staff", "owner", "supervisor"]),
    task("shift-request", "My workspace", "Request a time change", "staff", "/me#my-schedule",
         "Request a Time adjustment for Mara’s Wednesday {wed} shift to 09:00–18:00 on the same date. Use reason Training transport change. Submit the request without changing the shift yourself.",
         ["Expand Request a shift change and choose your Wednesday shift.", "Select Time adjustment and enter the requested hours.", "Explain the reason, confirm accuracy, and submit.", "Check the request shows Pending."],
         "shift_request", ["staff", "owner", "supervisor"]),
    task("request-leave", "My workspace", "Submit a leave request", "staff", "/me#my-leave",
         "Request one day of Vacation Leave on {leave_day}, reason Training family appointment. Check the balance first.",
         ["Open Leave and check the available training credit.", "Select Vacation Leave and use the assigned date for both start and end.", "Enter the reason and submit. Check the Pending request."],
         "leave_request", ["staff", "owner", "supervisor"]),
    task("payslip", "My workspace", "Read your own payslip", "staff", "/me#my-payslips",
         "Mara’s fictional approved payslip has ₱1,000 gross pay, ₱100 deductions, and ₱900 net pay. Review the employee copy in My payslips.",
         ["Find the approved training run in My payslips.", "Open the employee copy and compare earnings, deductions, and net pay."],
         "decision", ["staff", "owner", "payroll"], question={"prompt": "Which amount is Mara’s take-home pay in this example?", "options": ["₱1,000", "₱900", "₱100"], "answer": 1,
         "why": "Net pay is gross pay less deductions: ₱1,000 − ₱100 = ₱900. Ask payroll to investigate a discrepancy."}),
    task("approve-leave", "People & HR", "Review an employee leave request", "supervisor", "/hr",
         "Review Mara’s one-day Vacation Leave request for {leave_day}. Coverage and entitlement have been checked for this fictional case. Approve it with note Training coverage confirmed.",
         ["Find Mara’s Pending request in HR and leave.", "Compare its dates, reason, and balance with this assignment.", "Approve and save the assigned review note."],
         "approve_leave", ["owner", "supervisor"]),
    task("cash-request", "Cash advances", "Record an advance request", "owner", "/cash-advances",
         "Create a Pending cash advance for Mara Santos, request date {today}, amount ₱500, repayment per cutoff ₱100, note Training transport advance. Do not release it.",
         ["Choose Add request and select Mara. This records the request, not money handed out.", "Enter the assigned date, amount, and repayment amount.", "Save as Pending. Verify the record before release; a request is not a repayment or a payroll deduction."],
         "cash_request", ["owner", "payroll"], reminder="A request, an approval, and a release are different events. A pending request is not cash paid."),
    task("cash-release", "Cash advances", "Release an approved example advance", "owner", "/cash-advances",
         "Mara’s ₱500 training advance is Approved. Release it by Bank transfer with reference TRAIN-CA-001. Confirm the repayment plan remains ₱100 per cutoff.",
         ["Open the approved advance and check Mara, amount, and repayment plan.", "After confirming the fictional funds were actually handed out, choose Release, Bank transfer, and the assigned reference.", "Confirm release and inspect the resulting Released record."],
         "cash_release", ["owner"]),
    task("payroll-draft", "Payroll", "Prepare a payroll draft", "payroll", "/cutoff?start={pay_start}&end={pay_end}&payout={payout}",
         "Prepare the Semi-monthly Draft for {pay_start} through {pay_end}, payout {payout}. Review the checks and employee totals first.",
         ["Open the assigned completed cutoff and check its dates.", "Inspect the preview and resolve any blocking checks.", "Check From, To and Payment date separately. The payment date can be earlier than today, but not earlier than To. If it was already paid, use the actual date, not today. In this sample use the assigned payout, then choose Create payroll draft.", "Open the saved run and confirm Draft status."],
         "draft", ["owner", "payroll"], reminder="These figures teach the app workflow. Your trainer sets the real payroll policy and confirms live computations."),
    task("payroll-submit", "Payroll", "Submit a draft for Owner review", "payroll", "/payroll/runs/1",
         "The Draft Training approval case covers {pay_start} through {pay_end}. Review Mara’s 8 regular hours, ₱1,000 gross and net pay, and the validation checks. Submit it for Owner review without approving or marking it Paid.",
         ["Open the saved Draft and compare the employee line with the assignment.", "Check the run dates, deductions, and validation results.", "Choose Submit for owner review.", "Confirm For Owner Review status and hand it over to the Owner."],
         "submit_review", ["owner", "payroll"], reminder="Preparation, review, approval, and confirmed payment are separate steps."),
    task("payroll-approve", "Payroll", "Review and approve a prepared run", "owner", "/payroll/runs/1",
         "Payroll prepared Training approval case for {pay_start} through {pay_end}. Review Mara’s 8 regular hours and ₱1,000 net pay, then approve the run.",
         ["Review the run dates, preparation identity, checks, and employee line.", "Use the approval controls as Owner.", "Confirm Approved status; approval alone does not mean Paid."],
         "approve_run", ["owner"]),
    task("payroll-paid", "Payroll", "Record payment once", "owner", "/payroll/runs/1",
         "Training approval case is Approved and the example payment has been confirmed. Mark it Paid with reference TRAIN-PAY-001.",
         ["Recheck the Approved run, employee, and net total.", "Choose Mark paid, enter the confirmation text, and use the assigned payment reference.", "Confirm Paid status, the actual payment date and reference. Do not record another payment."],
         "paid", ["owner"], reminder="In real work, mark Paid only after the actual payment is confirmed."),
    task("benefits", "Payroll", "Understand a monthly benefits position", "payroll", "/payroll/benefits",
         "A monthly benefits row says Pending next cutoff. The next cutoff has not yet been processed.",
         ["Read the calendar month, amounts already deducted, and amounts still due.", "Check the related payroll runs and payment evidence before recording a separate settlement."],
         "decision", ["owner", "payroll"], question={"prompt": "What is the appropriate response?", "options": ["Check month coverage and next cutoff before collecting again", "Collect the full amount a second time immediately", "Treat the label as proof the agency was paid"], "answer": 0,
         "why": "Pending next cutoff describes collection coverage. It does not prove remittance or justify duplicate collection."}),
    task("paid-correction", "Payroll", "Handle a correction after payment", "payroll", "/payroll/runs",
         "An error is discovered after a payroll run was paid. The bank payment has already happened.",
         ["Keep the paid record and its evidence.", "Use the supported correction or revision process with an explanation, review, and approval."],
         "decision", ["owner", "payroll"], question={"prompt": "How should you proceed?", "options": ["Delete the paid run and pretend it never happened", "Use a documented correction/revision and review its payment effect", "Mark the same run paid again"], "answer": 1,
         "why": "A correction must preserve the paid history and account for the difference. Do not duplicate repayments or payments."}),
    task("final-staff", "Independent checks", "Employee shift handover", "staff", "/me",
         "Without the guided steps: acknowledge the published week {week}; submit a Time adjustment for Wednesday {wed} to 09:00–18:00, reason Training transport change; request Vacation Leave on {leave_day}, reason Training family appointment.",
         [], "final_staff", ["staff"], final=True),
    task("final-supervisor", "Independent checks", "Manager scheduling check", "supervisor", "/schedule?week_start={week}&day={wed}",
         "Without the guided steps: change Mara’s Wednesday {wed} shift to 10:00–19:00, keeping its date and 60-minute break. Publish the week {week} with note Training coverage checked. Mark Leo’s Sunday {sun} as Rest Day.",
         [], "final_supervisor", ["supervisor"], final=True),
    task("final-payroll", "Independent checks", "Payroll preparation check", "payroll", "/cutoff?start={pay_start}&end={pay_end}&payout={payout}",
         "Without the guided steps: create the Semi-monthly Draft for {pay_start} through {pay_end}, payout {payout}. Keep it unapproved. Record a Pending ₱500 cash advance request for Mara dated {today}, repayment ₱100 per cutoff, note Training transport advance.",
         [], "final_payroll", ["payroll"], final=True),
    task("final-owner", "Independent checks", "Owner approval and payment check", "owner", "/payroll/runs/1",
         "Without the guided steps: review Training approval case, approve it, and record the confirmed example payment with reference TRAIN-PAY-001. Release Mara’s approved ₱500 advance by Bank transfer with reference TRAIN-CA-001.",
         [], "final_owner", ["owner"], final=True),
]
BY_ID = {lesson["id"]: lesson for lesson in ALL}


def public(lesson, dates):
    def fill(value):
        if isinstance(value, str):
            return value.format(**dates)
        if isinstance(value, list):
            return [fill(x) for x in value]
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items() if k not in {"answer", "why"}}
        return value
    return fill({k: v for k, v in lesson.items() if k != "rule"})
