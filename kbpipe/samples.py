"""Sample knowledge base + golden evaluation set used by `kbpipe init` and the simulator."""
from __future__ import annotations

import json
from pathlib import Path

DOCS = {
    "refund-policy.md": """# Refund Policy
Customers can request a full refund within 30 days of delivery. Refunds are issued to the original
payment method and usually arrive within 5 to 7 business days. Opened software licences are not
eligible for a refund. To start a refund, open the Orders page and choose Request Refund.
""",
    "shipping.md": """# Shipping
Standard shipping takes 3 to 5 business days within India. Express shipping delivers in 1 to 2
business days for an extra fee of 149 rupees. Orders above 999 rupees ship free. A tracking link is
emailed as soon as the parcel leaves our warehouse in Bengaluru.
""",
    "account-security.md": """# Account Security
To reset your password, click Forgot Password on the sign-in page and follow the link sent to your
registered email. Reset links expire after 15 minutes. We strongly recommend enabling two-factor
authentication from Settings, then Security. Support staff will never ask for your one-time code.
""",
    "warranty.md": """# Warranty
All hardware products include a one-year manufacturer warranty covering defects in materials and
workmanship. Accidental damage and water damage are not covered. Extended warranty plans of two or
three years can be purchased within 60 days of delivery.
""",
    "contact.html": """<html><body><h1>Contact Support</h1>
<p>Our support team is available Monday to Saturday from 9 AM to 8 PM IST.</p>
<p>Live chat is the fastest channel. For billing escalations write to the billing desk at
billing.desk@example.com or call +91 98765 43210.</p></body></html>
""",
}

GOLDEN = [
    {"question": "How many days do I have to request a refund?", "expected_keywords": ["30 days"],
     "expected_source": "refund-policy.md"},
    {"question": "How long does standard shipping take?", "expected_keywords": ["3 to 5 business days"],
     "expected_source": "shipping.md"},
    {"question": "Is shipping free for big orders?", "expected_keywords": ["999"],
     "expected_source": "shipping.md"},
    {"question": "How do I reset my password?", "expected_keywords": ["forgot password"],
     "expected_source": "account-security.md"},
    {"question": "Does the warranty cover water damage?", "expected_keywords": ["water damage"],
     "expected_source": "warranty.md"},
    {"question": "What hours is the support team available?", "expected_keywords": ["9 am to 8 pm"],
     "expected_source": "contact.html"},
    {"question": "Can I get a refund for opened software licences?", "expected_keywords": ["not eligible"],
     "expected_source": "refund-policy.md"},
    {"question": "What is the weather on Mars today?", "expected_source": None},
    {"question": "Who won the cricket match yesterday?", "expected_source": None},
]


def write_samples(source_dir: Path, eval_path: Path) -> None:
    source_dir.mkdir(parents=True, exist_ok=True)
    for name, text in DOCS.items():
        (source_dir / name).write_text(text, encoding="utf-8")
    eval_path.parent.mkdir(parents=True, exist_ok=True)
    eval_path.write_text(json.dumps(GOLDEN, indent=2) + "\n", encoding="utf-8")
