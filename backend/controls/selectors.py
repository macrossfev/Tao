"""selectors.py - Tao page template: real DOM locators + identity reads.

Names come from the shipped frontend sources (tao-control-1224 #1, offline
phase): frontend/index.html and frontend/app.js.
"""

from __future__ import annotations

# Real DOM anchors (frontend/index.html):
#   textarea#prompt-input / button#send-btn  (footer composer, seat chat)
#   #seat-title            seat identity text
#   .ui-conv[data-ui-sid]  conversation rail rows; data-ui-state == "current"
#   .ui-conv-title         conversation title text
#   .ui-review-head        history-review banner (stream not the live session)
#   #chat-stream           live conversation stream
#   .bubble.user / .bubble.agent  message bubbles
TAO_TEMPLATE = {
    "name": "tao",
    "selectors": {
        "seat": "#seat-title",
        "conv_row": ".ui-conv[data-ui-sid]",
        "conv_state_attr": "data-ui-state",
        "conv_state_current": "current",
        "conv_title": ".ui-conv-title",
        "review_head": ".ui-review-head",
        "field": "#prompt-input",
        "button": "#send-btn",
        "stream": "#chat-stream",
        "bubble": ".bubble",
    },
    # Page identity = document.title ('Tao · <pack name>' per app.js:630)
    "page_identity": "document.title",
    # Session identity = data-ui-sid of the unique data-ui-state=current row
    "session_identity": "conv_row[current].data-ui-sid",
}
