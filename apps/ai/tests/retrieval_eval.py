"""A small fixed evaluation set for retrieval (step 8 decision N2): an invented staff handbook and 30 questions.

Each question names the section that answers it. The test indexes the handbook through the real ingestion pipeline,
asks every question, and reports recall at 8 (how often the right section is in the top 8). The same texts calibrate
the offline `local` embedder's floors (test T15). Every name and number here is invented.

It is deliberately small and written in plain words: it guards against a change that makes search clearly worse, and
it is the seed of the real golden set in step 16, which will use real documents and a real embedding model.
"""

SECTIONS: dict[str, str] = {
    "Annual leave": (
        "New employees receive twenty days of annual leave in their first year. After five years of service the "
        "allowance grows to twenty five days. Unused annual leave can be carried over to the next year, up to five "
        "days, and must be taken before the end of March."
    ),
    "Sick leave": (
        "Sick leave is paid for up to ten days in each calendar year. An employee who is ill for more than three days "
        "in a row must send a doctor's note to their manager. Longer illness is handled with the health insurance."
    ),
    "Parental leave": (
        "Parents may take up to sixteen weeks of paid parental leave after the birth or adoption of a child. The leave "
        "can be split into two blocks and must start within one year of the birth or adoption."
    ),
    "Working hours": (
        "The standard working week is thirty eight hours. Core hours are from ten in the morning until three in the "
        "afternoon; outside core hours staff choose when they start and finish their working day."
    ),
    "Remote work": (
        "Staff may work from home up to three days a week when their manager agrees. A laptop and a headset are "
        "provided, and the company pays a monthly allowance towards internet costs for remote work."
    ),
    "Travel expenses": (
        "Business travel is booked through the travel desk. Train tickets in second class and economy flights are "
        "reimbursed. Hotel costs are paid up to the city limit listed by the travel desk."
    ),
    "Expense claims": (
        "Expense claims are submitted in the finance portal within thirty days, with the receipts attached as photos "
        "or scans. Claims without receipts are refused. Approved claims are paid with the next salary."
    ),
    "Salary payment": (
        "Salaries are paid on the twenty fifth of each month by bank transfer. When the twenty fifth falls on a "
        "weekend or a public holiday, payment is made on the working day before. Payslips are in the payroll portal."
    ),
    "Pension plan": (
        "The company pension plan matches employee contributions up to five percent of the gross salary. Employees "
        "join automatically after three months and may change their contribution once per quarter."
    ),
    "Probation period": (
        "Every new contract starts with a probation period of six months. During probation either side may end the "
        "contract with two weeks of notice. A review meeting takes place before the probation ends."
    ),
    "Notice period": (
        "After probation the notice period is one month for the first two years of employment and three months "
        "after that. Notice must be given in writing to the human resources team."
    ),
    "Security badges": (
        "Every employee receives a security badge on the first day. The badge opens the main entrance and the "
        "parking garage. A lost badge must be reported to reception at once so it can be blocked."
    ),
    "Password policy": (
        "Passwords must be at least fourteen characters long and are never shared or written down. Two factor "
        "authentication is required for email and every internal system. Suspected phishing goes to the IT team."
    ),
    "Training budget": (
        "Each employee has a training budget of one thousand five hundred euros per year for courses, conferences "
        "and books. Training requests are approved by the manager before booking."
    ),
    "Company car": (
        "Sales staff who drive more than twenty thousand kilometres a year may lease a company car. Fuel is paid "
        "with a fuel card, and private use is taxed as a benefit in kind."
    ),
}

# (question, the section that answers it). Questions use some of the section's own words, as people do, and some of
# their own; the `local` embedder matches words, so a question with none of the section's words cannot be found by it.
QUESTIONS: list[tuple[str, str]] = [
    ("How many days of annual leave do new employees get?", "Annual leave"),
    ("Can I carry over unused annual leave to next year?", "Annual leave"),
    ("When do I need a doctor's note for sick leave?", "Sick leave"),
    ("How many paid sick days are there per year?", "Sick leave"),
    ("How long is parental leave after a birth?", "Parental leave"),
    ("Can parental leave be split into blocks?", "Parental leave"),
    ("What are the core working hours?", "Working hours"),
    ("How many hours is the standard working week?", "Working hours"),
    ("How many days a week can I work from home?", "Remote work"),
    ("Does the company pay for internet when I work remotely?", "Remote work"),
    ("Are economy flights reimbursed for business travel?", "Travel expenses"),
    ("Who books hotel and train tickets for travel?", "Travel expenses"),
    ("How do I submit an expense claim?", "Expense claims"),
    ("What happens to claims without receipts?", "Expense claims"),
    ("On which day are salaries paid?", "Salary payment"),
    ("Where can I find my payslips?", "Salary payment"),
    ("How much does the pension plan match?", "Pension plan"),
    ("When do employees join the pension plan?", "Pension plan"),
    ("How long is the probation period?", "Probation period"),
    ("What notice applies during probation?", "Probation period"),
    ("What is the notice period after two years of employment?", "Notice period"),
    ("How must notice be given to human resources?", "Notice period"),
    ("What does the security badge open?", "Security badges"),
    ("What should I do if I lose my badge?", "Security badges"),
    ("How long must passwords be?", "Password policy"),
    ("Is two factor authentication required for email?", "Password policy"),
    ("How big is the yearly training budget?", "Training budget"),
    ("Who approves training requests and conferences?", "Training budget"),
    ("Who may lease a company car?", "Company car"),
    ("How is private use of the company car taxed?", "Company car"),
]


def handbook_markdown() -> bytes:
    parts = ["# Staff handbook"]
    for title, text in SECTIONS.items():
        parts.append(f"## {title}\n\n{text}")
    return "\n\n".join(parts).encode()
