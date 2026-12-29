"""Tiny local component for keeping a dashboard session across page refreshes."""
from pathlib import Path

import streamlit.components.v1 as components

_component = components.declare_component(
    "agridrone_auth_storage",
    path=str(Path(__file__).resolve().parent / "components" / "remember_sign_in"),
)


def browser_session(action: str = "read", token: str = "", key: str = "agridrone_auth_storage"):
    return _component(action=action, token=token, default=None, key=key)
