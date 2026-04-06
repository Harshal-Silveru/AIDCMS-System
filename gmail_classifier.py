"""
AIDCMS Gmail Classifier
Fetches Gmail emails, classifies them with AI, extracts tasks/deadlines,
and prepares clutter-intelligence data for the frontend.
"""

import os
import json
from typing import Optional, List
from dataclasses import dataclass, field
from dotenv import load_dotenv
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
import google.generativeai as genai
import requests

load_dotenv()

SCOPES = ['https://www.googleapis.com/auth/gmail.modify']
SETTINGS_FILE = os.path.join(os.path.dirname(__file__), "settings.json")


def load_ai_settings():
    if os.path.exists(SETTINGS_FILE):
        with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {}


@dataclass
class Email:
    id: str
    subject: str
    sender: str
    snippet: str
    date: str
    category: str = ""
    priority: int = 0
    summary: str = ""

    # New AIDCMS fields
    tasks: List[str] = field(default_factory=list)
    deadlines: List[str] = field(default_factory=list)
    clutter_score: int = 0
    recommendation: str = ""
    action_type: str = "retain"
    urgency_reason: str = ""
    needs_reminder: bool = False


class AIProvider:
    """Wrapper for multiple AI providers."""

    PROVIDERS = {
        "gemini": {
            "name": "Google Gemini",
            "models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.5-flash-lite", "gemini-2.0-flash"],
            "default": "gemini-2.5-flash"
        },
        "openai": {
            "name": "OpenAI",
            "models": ["gpt-4o-mini", "gpt-4o", "gpt-4-turbo", "gpt-3.5-turbo"],
            "default": "gpt-4o-mini"
        },
        "openrouter": {
            "name": "OpenRouter",
            "models": [
                "google/gemini-2.5-flash",
                "google/gemini-2.5-pro",
                "anthropic/claude-3.5-sonnet",
                "openai/gpt-4o-mini",
                "meta-llama/llama-3.1-70b-instruct"
            ],
            "default": "google/gemini-2.5-flash"
        }
    }

    def __init__(self):
        self.reload_settings()

    def reload_settings(self):
        self.settings = load_ai_settings()
        self.provider = self.settings.get("ai_provider", "gemini")
        self.model = self.settings.get("ai_model", self.PROVIDERS[self.provider]["default"])
        self.api_key = self.settings.get("ai_api_key", os.getenv("GEMINI_API_KEY", ""))

    def generate(self, prompt: str) -> str:
        self.reload_settings()

        if self.provider == "gemini":
            return self._gemini(prompt)
        elif self.provider == "openai":
            return self._openai(prompt)
        elif self.provider == "openrouter":
            return self._openrouter(prompt)

        raise ValueError(f"Unknown provider: {self.provider}")

    def _gemini(self, prompt: str) -> str:
        genai.configure(api_key=self.api_key)
        model = genai.GenerativeModel(self.model)
        response = model.generate_content(prompt)
        return response.text

    def _openai(self, prompt: str) -> str:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        data = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3
        }
        resp = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=data)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    def _openrouter(self, prompt: str) -> str:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        data = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3
        }
        resp = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=data)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


class GmailClassifier:
    def __init__(self):
        self.gmail_service = None
        self.ai = AIProvider()

    def authenticate_gmail(self) -> None:
        """Authenticate with Gmail API."""
        creds = None
        token_path = os.path.join(os.path.dirname(__file__), 'token.json')
        client_path = os.path.join(os.path.dirname(__file__), 'client.json')

        if not os.path.exists(client_path):
            raise FileNotFoundError("OAuth not configured. Please complete setup wizard first.")

        if os.path.exists(token_path):
            creds = Credentials.from_authorized_user_file(token_path, SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(client_path, SCOPES)
                creds = flow.run_local_server(port=9090, open_browser=True)

            with open(token_path, 'w', encoding='utf-8') as token:
                token.write(creds.to_json())

        self.gmail_service = build('gmail', 'v1', credentials=creds)
        print("✓ Gmail connection successful!")

    def fetch_emails(self, max_results: int = 20, after_date: str = None) -> list[Email]:
        """Fetch emails from Gmail. If after_date is provided, fetch only newer emails."""
        query = ""
        if after_date:
            query = f"after:{after_date}"

        results = self.gmail_service.users().messages().list(
            userId='me',
            maxResults=max_results,
            labelIds=['INBOX'],
            q=query
        ).execute()

        messages = results.get('messages', [])
        emails = []

        for msg in messages:
            msg_data = self.gmail_service.users().messages().get(
                userId='me',
                id=msg['id'],
                format='metadata',
                metadataHeaders=['Subject', 'From', 'Date']
            ).execute()

            headers = {h['name']: h['value'] for h in msg_data.get('payload', {}).get('headers', [])}

            emails.append(Email(
                id=msg['id'],
                subject=headers.get('Subject', '(No Subject)'),
                sender=headers.get('From', 'Unknown'),
                snippet=msg_data.get('snippet', ''),
                date=headers.get('Date', '')
            ))

        print(f"✓ {len(emails)} emails fetched" + (f" (after {after_date})" if after_date else ""))
        return emails

    def _clean_json_response(self, response: str) -> str:
        content = response.strip()

        if content.startswith("```json"):
            content = content[7:]
        elif content.startswith("```"):
            content = content[3:]

        if content.endswith("```"):
            content = content[:-3]

        return content.strip()

    def _safe_list(self, value):
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []

    def _get_user_profile(self) -> str:
        settings = load_ai_settings()
        return settings.get("user_profile", "student")

    def calculate_clutter_score(
        self,
        category: str,
        priority: int,
        tasks: List[str],
        deadlines: List[str],
        action_type: str
    ) -> int:
        """
        Higher score = more clutter / lower value.
        Lower score = more useful / actionable.
        """

        score = 0

        if category in ["PROMOSYON", "SPAM"]:
            score += 35
        elif category == "SOSYAL":
            score += 20
        elif category == "DİĞER":
            score += 15
        elif category in ["İŞ", "FATURA", "KİŞİSEL"]:
            score += 5

        # Priority meaning: 1 = highest, 5 = lowest
        if priority >= 4:
            score += 25
        elif priority == 3:
            score += 12
        else:
            score += 2

        if not tasks:
            score += 10

        if deadlines:
            score -= 12

        if action_type == "delete":
            score += 15
        elif action_type == "archive":
            score += 10
        elif action_type in ["retain", "follow_up"]:
            score -= 5

        score = max(0, min(100, score))
        return score

    def fallback_enrich_email(self, email: Email):
        """Fallback rules when AI JSON fails or fields are missing."""

        subject_snippet = f"{email.subject} {email.snippet}".lower()

        if not email.category:
            if any(k in subject_snippet for k in ["invoice", "bill", "payment", "receipt"]):
                email.category = "FATURA"
            elif any(k in subject_snippet for k in ["meeting", "project", "client", "work", "assignment", "exam"]):
                email.category = "İŞ"
            elif any(k in subject_snippet for k in ["offer", "sale", "discount", "promo"]):
                email.category = "PROMOSYON"
            elif any(k in subject_snippet for k in ["unsubscribe", "lottery", "winner", "free money"]):
                email.category = "SPAM"
            elif any(k in subject_snippet for k in ["friend", "social", "community"]):
                email.category = "SOSYAL"
            elif any(k in subject_snippet for k in ["family", "personal", "birthday"]):
                email.category = "KİŞİSEL"
            else:
                email.category = "DİĞER"

        if not email.priority or email.priority < 1 or email.priority > 5:
            email.priority = 3

        if not email.summary:
            email.summary = email.snippet[:120] if email.snippet else "No summary available."

        if not email.recommendation:
            if email.category in ["SPAM", "PROMOSYON"] and email.priority >= 4:
                email.recommendation = "Low-value clutter email. Safe to archive or remove."
                email.action_type = "delete"
                email.urgency_reason = "Promotional or spam-like and low priority."
            elif email.deadlines:
                email.recommendation = "Contains a deadline. Keep and act soon."
                email.action_type = "retain"
                email.urgency_reason = "Deadline detected."
            elif email.category == "SOSYAL" and email.priority >= 4:
                email.recommendation = "Low urgency social content. Archive for later."
                email.action_type = "archive"
                email.urgency_reason = "Low-priority social email."
            else:
                email.recommendation = "Useful or potentially relevant email. Keep for now."
                email.action_type = "retain"
                email.urgency_reason = "General relevance."

        email.needs_reminder = bool(email.deadlines or (email.tasks and email.priority <= 2))
        email.clutter_score = self.calculate_clutter_score(
            email.category,
            email.priority,
            email.tasks,
            email.deadlines,
            email.action_type
        )

    def classify_emails(self, emails: list[Email]) -> list[Email]:
        """Classify emails with AI and enrich them with AIDCMS fields."""
        user_profile = self._get_user_profile()

        email_data = [
            {
                "subject": e.subject,
                "sender": e.sender,
                "snippet": e.snippet
            }
            for e in emails
        ]

        prompt = f"""
You are an AI assistant inside AIDCMS (AI Digital Clutter Management System).

Analyze the following emails and return ONLY a valid JSON array.

User profile: {user_profile}

IMPORTANT:
The same email MUST be classified differently depending on the user profile.

-----------------------------------
CATEGORIES (STRICT)
-----------------------------------
İŞ, FATURA, SOSYAL, PROMOSYON, SPAM, KİŞİSEL, DİĞER

-----------------------------------
PRIORITY SCALE
-----------------------------------
1 = highest importance
2 = high
3 = medium
4 = low
5 = very low

-----------------------------------
PROFILE-SPECIFIC BEHAVIOR
-----------------------------------

STUDENT:
- Assignments, exams, college notices, internship emails, buildathons, registrations → PRIORITY 1 or 2
- Academic deadlines → ALWAYS HIGH priority
- Academic emails must feel IMPORTANT
- urgency_reason must mention "academic", "study", "submission", or "college"

PROFESSIONAL:
- Clients, meetings, HR, job emails, project updates, deadlines → PRIORITY 1 or 2
- Work-related communication must feel IMPORTANT
- urgency_reason must mention "work", "project", "client", or "meeting"

REMOTE WORKER:
- Collaboration, remote meetings, async updates, team tasks → PRIORITY 1 or 2
- Follow-up emails must often be "follow_up"

-----------------------------------
STRICT DIFFERENTIATION RULE
-----------------------------------
- If an email is academic → HIGH priority ONLY in student profile
- If an email is work-related → HIGH priority ONLY in professional profile
- Otherwise reduce priority

-----------------------------------
OUTPUT FORMAT (STRICT JSON)
-----------------------------------

[
  {{
    "index": 0,
    "category": "...",
    "priority": 1-5,
    "summary": "...",
    "tasks": [],
    "deadlines": [],
    "recommendation": "...",
    "action_type": "...",
    "urgency_reason": "...",
    "needs_reminder": true/false
  }}
]

-----------------------------------
GENERAL RULES
-----------------------------------
- tasks and deadlines must ALWAYS be arrays
- Promotional and spam → LOW priority
- recommendation must be actionable
- action_type must be one of: retain, archive, delete, follow_up
- DO NOT return same priorities for all profiles
- Return JSON only

-----------------------------------
EMAILS
-----------------------------------
{json.dumps(email_data, ensure_ascii=False, indent=2)}
"""

        response = self.ai.generate(prompt)

        try:
            content = self._clean_json_response(response)
            classifications = json.loads(content)

            for item in classifications:
                idx = item.get("index", 0)
                if idx < 0 or idx >= len(emails):
                    continue

                email = emails[idx]
                email.category = item.get("category", "DİĞER")
                email.priority = item.get("priority", 3)
                email.summary = item.get("summary", "")
                email.tasks = self._safe_list(item.get("tasks", []))
                email.deadlines = self._safe_list(item.get("deadlines", []))
                email.recommendation = item.get("recommendation", "")
                email.action_type = item.get("action_type", "retain")
                email.urgency_reason = item.get("urgency_reason", "")
                email.needs_reminder = bool(item.get("needs_reminder", False))

                # Always compute clutter score locally for consistency
                email.clutter_score = self.calculate_clutter_score(
                    email.category,
                    email.priority,
                    email.tasks,
                    email.deadlines,
                    email.action_type
                )

                self.fallback_enrich_email(email)

        except Exception as e:
            print(f"⚠ AI response parse failed: {e}")
            for email in emails:
                self.fallback_enrich_email(email)

        print("✓ Emails classified and enriched for AIDCMS")
        return sorted(emails, key=lambda x: (x.priority, x.clutter_score))

    def display_results(self, emails: list[Email]) -> None:
        priority_colors = {1: "🔴", 2: "🟠", 3: "🟡", 4: "🟢", 5: "⚪"}
        category_icons = {
            "İŞ": "💼",
            "FATURA": "💰",
            "SOSYAL": "👥",
            "PROMOSYON": "🏷️",
            "SPAM": "🚫",
            "KİŞİSEL": "👤",
            "DİĞER": "📧"
        }

        print("\n" + "=" * 90)
        print("📬 AIDCMS EMAIL INTELLIGENCE RESULTS")
        print("=" * 90)

        categories = {}
        for email in emails:
            categories.setdefault(email.category, []).append(email)

        category_order = ["İŞ", "FATURA", "KİŞİSEL", "SOSYAL", "DİĞER", "PROMOSYON", "SPAM"]

        for cat in category_order:
            if cat not in categories:
                continue

            icon = category_icons.get(cat, "📧")
            print(f"\n{icon} {cat} ({len(categories[cat])} emails)")
            print("-" * 50)

            for email in categories[cat]:
                p_icon = priority_colors.get(email.priority, "⚪")
                sender_short = email.sender[:30] + "..." if len(email.sender) > 30 else email.sender
                subject_short = email.subject[:60] + "..." if len(email.subject) > 60 else email.subject

                print(f"{p_icon} [{email.priority}] {subject_short}")
                print(f"   From: {sender_short}")
                print(f"   Summary: {email.summary}")
                print(f"   Tasks: {', '.join(email.tasks) if email.tasks else 'None'}")
                print(f"   Deadlines: {', '.join(email.deadlines) if email.deadlines else 'None'}")
                print(f"   Recommendation: {email.recommendation}")
                print(f"   Action: {email.action_type}")
                print(f"   Clutter Score: {email.clutter_score}")
                print(f"   Urgency Reason: {email.urgency_reason or 'N/A'}")
                print(f"   Needs Reminder: {'Yes' if email.needs_reminder else 'No'}")
                print()


def main():
    print("🚀 AIDCMS Gmail Classifier Starting...\n")

    classifier = GmailClassifier()
    classifier.authenticate_gmail()
    emails = classifier.fetch_emails(max_results=15)
    classified_emails = classifier.classify_emails(emails)
    classifier.display_results(classified_emails)


if __name__ == "__main__":
    main()