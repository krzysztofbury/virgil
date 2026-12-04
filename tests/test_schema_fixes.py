"""Schema regressions: llm_providers CHECK removal (012) and exercise archive (013)."""

import sqlite3

from tests.helpers import user_db_path


def test_llm_provider_accepts_litellm_names(auth_client):
    """Migration 007 renames claude→anthropic and the UI offers mistral/groq/
    ollama — the original CHECK(provider IN ('claude','openai','gemini'))
    rejected all of them."""
    conn = sqlite3.connect(user_db_path())
    try:
        for provider in ("anthropic", "mistral", "groq", "ollama", "other"):
            conn.execute(
                "INSERT INTO llm_providers (provider, api_key_enc, model, is_active) VALUES (?, 'enc', 'm', 0)",
                (provider,),
            )
        conn.commit()
        n = conn.execute("SELECT COUNT(*) FROM llm_providers").fetchone()[0]
        assert n >= 5
        conn.execute("DELETE FROM llm_providers")
        conn.commit()
    finally:
        conn.close()
