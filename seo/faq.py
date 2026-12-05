"""Single source of truth for the landing-page FAQ.

The visible FAQ section and the FAQPage JSON-LD structured data are both
rendered from this list so they can never drift apart.
"""

FAQ_ITEMS = [
    {
        "question": "What is FBR digital invoicing?",
        "answer": (
            "FBR digital invoicing is Pakistan's Federal Board of Revenue system for "
            "reporting sales tax invoices in real time. Invoxa creates your invoices, "
            "validates them against the FBR Digital Invoicing API and submits them "
            "electronically, so your business stays compliant without manual portals."
        ),
    },
    {
        "question": "Do I need an FBR API token to use Invoxa?",
        "answer": (
            "Yes. Each company stores its own FBR API token and chooses sandbox or "
            "production inside Invoxa. You can test everything in the sandbox first, "
            "then switch to production when FBR activates your integration."
        ),
    },
    {
        "question": "Can I import invoices in bulk instead of typing them?",
        "answer": (
            "Yes. Upload CSV or Excel files, or use the Invoxa Windows agent to sync "
            "exports from your existing billing software. Every import is validated "
            "row by row and duplicate invoices are detected automatically."
        ),
    },
    {
        "question": "How much does Invoxa cost?",
        "answer": (
            "Rs 8,000 one-time setup plus Rs 1,000 for the first month (Rs 9,000 to "
            "start), including 30 invoices per month. There are no hidden charges and "
            "no long-term contract."
        ),
    },
]
