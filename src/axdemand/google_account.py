"""Who asks Google, and what is worth repeating of its answers."""

from typing import Any

ANY_SERVICE = "https://www.googleapis.com/auth/cloud-platform"
# Google answers with whole pages. This much of one says what is wrong.
LETTERS_OF_AN_ERROR = 500


def credentials_for(account: str, scope: str) -> Any:
    """Whoever is signed in on this machine, or that person acting as the account for an hour."""
    if not account:
        return None  # Google's library finds out by itself
    import google.auth
    from google.auth import impersonated_credentials

    # Asked for in the account's own project, and not in the one gcloud was last used with.
    project = account.partition("@")[2].partition(".")[0]
    person, _ = google.auth.default(scopes=[ANY_SERVICE], quota_project_id=project)
    return impersonated_credentials.Credentials(  # type: ignore[no-untyped-call]
        source_credentials=person, target_principal=account, target_scopes=[scope]
    )


def in_one_line(error: Exception) -> str:
    """What Google says is wrong."""
    return " ".join(str(error).split())[:LETTERS_OF_AN_ERROR] or type(error).__name__
