from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_empty_social_scene_has_no_welcome_or_first_speaker_card() -> None:
    app_js = (ROOT / "ai_debate" / "static" / "app.js").read_text(encoding="utf-8")
    index_html = (ROOT / "ai_debate" / "templates" / "index.html").read_text(
        encoding="utf-8"
    )

    assert "isLiveScene(room) || room.messages.length > 0" in app_js
    assert "if (!room || isLiveScene(room)" in app_js
    assert "scene-empty-actions" not in app_js
    assert "让 ${participant.display_name} 先说" not in app_js
    assert "等待第一位角色开口" not in app_js
    assert 'id="welcome-card"' in index_html  # 普通群聊仍保留欢迎卡
    assert 'id="test-mode-button"' in index_html
    assert 'id="test-briefing"' in index_html
    assert "test-mode.js" in index_html
    assert (ROOT / "ai_debate" / "static" / "test-mode.js").exists()


def test_app_shell_uses_percentage_viewport_without_fixed_or_dvh() -> None:
    style_css = (ROOT / "ai_debate" / "static" / "style.css").read_text(
        encoding="utf-8"
    )

    assert "height: 100dvh" not in style_css
    assert "position: fixed;\n  inset: 0;" not in style_css
    assert "width: 100%;\n  height: 100%;" in style_css


def test_chat_content_cannot_scroll_or_center_offscreen_horizontally() -> None:
    style_css = (ROOT / "ai_debate" / "static" / "style.css").read_text(
        encoding="utf-8"
    )

    assert "calc((100% - 920px) / 2)" not in style_css
    assert ".message-list { width: 100%; max-width: 100%; min-width: 0;" in style_css
    assert ".composer-panel > * { width: 100%; min-width: 0;" in style_css
    assert style_css.count("overflow-x: hidden;") >= 2
    assert ".message-body { max-width: calc(100vw" not in style_css
    assert ".main-panel { display: grid;" in style_css
    assert "max-width: 100%;" in style_css


def test_zoom_resize_resets_all_main_horizontal_scroll_positions() -> None:
    app_js = (ROOT / "ai_debate" / "static" / "app.js").read_text(
        encoding="utf-8"
    )

    assert "function resetHorizontalLayout()" in app_js
    assert '[".main-panel", "#chat-scroll", ".composer-panel"]' in app_js
    assert "element.scrollLeft = 0" in app_js
    assert 'window.addEventListener("resize", () =>' in app_js
