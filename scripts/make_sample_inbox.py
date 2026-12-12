"""Write the fictional demo inbox in sample_data/inbox (all names and companies are made up)."""
from email.message import EmailMessage
from pathlib import Path

EMAILS = [
    ("lead-001", "Sarah Mitchell", "sarah@brightpath-logistics.example", "Need an AI chatbot for customer order tracking",
     """Hi there,

We're a logistics company handling around 3,000 shipments a week and our support team is drowning in "where is my order" emails. We're looking for someone to build an AI chatbot that can answer order-status questions from our database and hand off to a human when needed.

Budget is around $12k and we'd like it live by end of the quarter. Can you send a proposal?

Thanks,
Sarah Mitchell
Head of Operations, BrightPath Logistics""", "sales_lead"),
    ("lead-002", "James Okoro", "james.okoro@gmail.com", "Quote for automating my Shopify reports",
     """Hello,

I run a small Shopify store and spend hours every Monday pulling sales numbers into a spreadsheet. Could you automate this? Budget is $800.

James""", "sales_lead"),
    ("lead-003", "Priya Nair", "priya@ledgerly.example", "Automate invoice processing ASAP",
     """Hi,

We receive ~400 supplier invoices a month as PDFs and key them into Xero by hand. We need to automate extraction and approval routing ASAP, our month-end close is next week and it's painful.

We have budget of $5,000 - $8,000 for a first version.

Best,
Priya Nair
Founder & CEO, Ledgerly""", "sales_lead"),
    ("lead-004", "Tom Becker", "tom@northwind-studio.example", "Exploring AI for our design agency",
     """Hey,

We're exploring how AI could help our agency, maybe something around proposals or client onboarding. No fixed plan yet, just looking for ideas and a rough idea of cost.

Cheers,
Tom
Project Manager, Northwind Studio""", "sales_lead"),
    ("support-001", "Elena Garcia", "elena@clientco.example", "Dashboard login not working since yesterday",
     """Hi team,

The analytics dashboard you built for us is showing an error when I log in since yesterday afternoon. My colleagues can't access it either. Could you take a look?

Elena""", "support"),
    ("partner-001", "Marcus Lee", "marcus@cloudscale.example", "Partnership: referral program for AI projects",
     """Hi,

I lead partnerships at CloudScale. We often get clients asking for custom AI work we don't do, and we'd love to partner with you on a referral basis. Open to a chat?

Marcus Lee
Director of Partnerships, CloudScale""", "partnership"),
    ("vendor-001", "Kevin Shaw", "kevin@leadgenius.example", "10x your agency's pipeline",
     """Hi,

We help agencies like yours book 20+ qualified calls a month with our platform. I'd love to show you how. Can we book a demo for Thursday?

Kevin""", "vendor_pitch"),
    ("spam-001", "Prize Department", "noreply@win-now.example", "Congratulations winner! Claim your crypto reward",
     """You are a WINNER. Claim your crypto reward today and get our guaranteed ranking SEO package free.""", "spam"),
    ("lead-005", "Aisha Rahman", "aisha.rahman@medibook.example", "Need help with appointment reminders",
     """Hello,

Our clinic group (6 locations) needs to automate appointment reminders and rescheduling over WhatsApp. We're hoping to launch within 3 weeks. Budget: $15k.

Regards,
Aisha Rahman
COO, MediBook Clinics""", "sales_lead"),
    ("support-002", "Daniel Kim", "daniel@retailhub.example", "Invoice is wrong for November",
     """Hi,

The invoice we received for November seems to be wrong, it lists 40 hours but we agreed on 30. Can someone check and send a corrected one?

Daniel""", "support"),
]

out = Path(__file__).resolve().parent.parent / "sample_data" / "inbox"
out.mkdir(parents=True, exist_ok=True)
labels = {}
for i, (mid, name, addr, subject, body, label) in enumerate(EMAILS):
    m = EmailMessage()
    m["From"] = f"{name} <{addr}>"
    m["To"] = "hello@youragency.example"
    m["Subject"] = subject
    m["Date"] = f"Mon, 07 Dec 2026 {9 + i:02d}:15:00 +0000"
    m["Message-ID"] = f"<{mid}@demo.example>"
    m.set_content(body)
    (out / f"{i + 1:02d}-{mid}.eml").write_bytes(bytes(m))
    labels[f"{mid}@demo.example"] = label
(out.parent / "labels.json").write_text(__import__("json").dumps(labels, indent=2))
print(f"wrote {len(EMAILS)} emails to {out}")
