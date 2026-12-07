"""Ask your meetings: questions answered by the local LLM from your transcripts, with sources."""

from __future__ import annotations

import re
import threading
from urllib.parse import quote, unquote

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..llm.ask import Answer, AskEngine
from ..llm.summarizer import fmt_ts
from ..services import Services
from . import theme
from .common import fmt_date, headline
from .icons import icon

EXAMPLES = (
    "What are my open action items?",
    "What did we decide last week?",
    "Which deadlines were mentioned recently?",
    "What risks or blockers came up?",
)
_CITE = re.compile(r"\[(\d{1,2})\]")


class _Bridge(QObject):
    status = Signal(str)
    started = Signal(object)   # Answer (sources known)
    piece = Signal(str)
    finished = Signal()
    failed = Signal(str)


class _Turn:
    def __init__(self, question: str):
        self.question = question
        self.answer: Answer | None = None
        self.text = ""
        self.error = ""


def _md_escape(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>#])", r"\\\1", text)


class AskPage(QWidget):
    open_meeting = Signal(str, object)

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        self.engine = AskEngine(svc.settings, svc.repo)
        self.turns: list[_Turn] = []
        self._stop = threading.Event()
        self._busy = False

        title = headline("Ask your meetings")
        self.scope = QComboBox()
        self.scope.addItem("All meetings", (None, None))
        self.scope.addItem("Last 7 days", (None, 7))
        self.scope.addItem("Last 30 days", (None, 30))
        self.scope.setToolTip("Which meetings to search")
        self.new_btn = QPushButton("New chat")
        theme.set_variant(self.new_btn, "outlined")
        self.new_btn.setIcon(icon("add", "primary"))
        self.new_btn.clicked.connect(self.clear)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(title, 1)
        top.addWidget(QLabel("Search in"))
        top.addWidget(self.scope)
        top.addWidget(self.new_btn)

        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self._link)
        self.status = QLabel()
        theme.set_role(self.status, "muted")

        self.input = QLineEdit(placeholderText="Ask anything, e.g. “What did Maria say about the launch date?”")
        theme.set_variant(self.input, "search")
        self.input.addAction(icon("auto_awesome", "primary"), QLineEdit.ActionPosition.LeadingPosition)
        self.input.returnPressed.connect(self.ask)
        self.ask_btn = QPushButton("Ask")
        self.ask_btn.setDefault(True)
        theme.set_variant(self.ask_btn, "filled")
        self.ask_btn.setIcon(icon("send", "onPrimary"))
        self.ask_btn.clicked.connect(self._ask_or_stop)
        bottom = QHBoxLayout()
        bottom.addWidget(self.input, 1)
        bottom.addWidget(self.ask_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.addLayout(top)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.status)
        lay.addLayout(bottom)

        self._bridge = _Bridge(self)
        self._bridge.status.connect(self.status.setText)
        self._bridge.started.connect(self._on_started)
        self._bridge.piece.connect(self._on_piece)
        self._bridge.finished.connect(self._on_finished)
        self._bridge.failed.connect(self._on_failed)
        self._render_timer = QTimer(self, singleShot=True, interval=80)
        self._render_timer.timeout.connect(self._render)
        self._render()

    # ------------------------------------------------------------------ public
    def focus(self) -> None:
        self.input.setFocus()

    def ask_about(self, mid: str) -> None:
        """Scope the conversation to one meeting (from the meeting view)."""
        m = self.svc.repo.get_meeting(mid) or {}
        label = f"This meeting: {(m.get('title') or mid)[:40]}"
        for i in range(self.scope.count() - 1, 2, -1):
            self.scope.removeItem(i)
        self.scope.addItem(label, (mid, None))
        self.scope.setCurrentIndex(self.scope.count() - 1)
        if self.turns:
            self.clear()
        self.focus()

    def clear(self) -> None:
        if self._busy:
            return
        self.turns.clear()
        self.status.clear()
        self._render()

    # ------------------------------------------------------------------ asking
    def _ask_or_stop(self) -> None:
        if self._busy:
            self._stop.set()
            self.status.setText("Stopping…")
        else:
            self.ask()

    def ask(self, question: str | None = None) -> None:
        q = (question or self.input.text()).strip()
        if not q or self._busy:
            return
        self.input.clear()
        history = [(t.question, t.text) for t in self.turns if t.text and not t.error][-2:]
        turn = _Turn(q)
        self.turns.append(turn)
        self._busy = True
        self._stop.clear()
        self.ask_btn.setText("Stop")
        self.ask_btn.setIcon(icon("stop", "onPrimary", filled=True))
        self.new_btn.setEnabled(False)
        self.scope.setEnabled(False)
        self._render()
        mid, days = self.scope.currentData()
        threading.Thread(target=self._work, args=(q, history, mid, days), daemon=True, name="ask").start()

    def _work(self, q: str, history, mid, days) -> None:
        b = self._bridge
        try:
            for item in self.engine.ask(q, history=history, meeting_id=mid, days=days, status=b.status.emit):
                if self._stop.is_set():
                    break
                if isinstance(item, Answer):
                    b.started.emit(item)
                else:
                    b.piece.emit(item)
            b.finished.emit()
        except Exception as e:  # Ollama down, model missing, ...
            b.failed.emit(str(e) or e.__class__.__name__)

    def _on_started(self, answer: Answer) -> None:
        self.turns[-1].answer = answer
        self.status.setText("Writing the answer…")
        self._render()

    def _on_piece(self, piece: str) -> None:
        self.turns[-1].text += piece
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _on_finished(self) -> None:
        self._done()
        self.status.setText("Stopped." if self._stop.is_set() else "")

    def _on_failed(self, msg: str) -> None:
        if "connect" in msg.lower() or "refused" in msg.lower():
            msg = f"Ollama isn't reachable at {self.svc.settings.ollama_host}. Start Ollama and try again."
        self.turns[-1].error = msg
        self._done()
        self.status.setText("")

    def _done(self) -> None:
        self._busy = False
        self.ask_btn.setText("Ask")
        self.ask_btn.setIcon(icon("send", "onPrimary"))
        self.new_btn.setEnabled(True)
        self.scope.setEnabled(True)
        self._render()
        self.input.setFocus()

    # ------------------------------------------------------------------ rendering
    def _render(self) -> None:
        bar = self.view.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        if not self.turns:
            examples = "\n".join(f"- [{e}](ask:{quote(e)})" for e in EXAMPLES)
            self.view.setMarkdown(
                "Ask a question about your meetings. Answers come from your own transcripts and summaries, "
                "with numbered sources you can click to hear that moment. Nothing leaves this computer.\n\n"
                f"**Try:**\n\n{examples}\n")
            return
        md = []
        for ti, t in enumerate(self.turns):
            md.append(f"#### {_md_escape(t.question)}\n")
            if t.error:
                md.append(f"⚠ {_md_escape(t.error)}\n")
            elif t.text:
                n_sources = len(t.answer.sources) if t.answer else 0
                md.append(_CITE.sub(lambda m, ti=ti: f"[\\[{m.group(1)}\\]](src:{ti}:{m.group(1)})"
                                    if 1 <= int(m.group(1)) <= n_sources else m.group(0), t.text) + "\n")
            elif self._busy and ti == len(self.turns) - 1:
                md.append("*…*\n")
            if t.answer and t.answer.sources and (t.text or not self._busy):
                cited = {int(c) for c in _CITE.findall(t.text)}
                lines = []
                for n, p in enumerate(t.answer.sources, 1):
                    if cited and n not in cited:
                        continue
                    where = "summary" if p.start is None else fmt_ts(p.start)
                    lines.append(f"- [\\[{n}\\] {_md_escape(p.title)} · {fmt_date(p.started_at)} · {where}]"
                                 f"(src:{ti}:{n})")
                if lines:
                    md.append("Sources:\n\n" + "\n".join(lines) + "\n")
            md.append("\n---\n")
        self.view.setMarkdown("\n".join(md))
        if at_bottom or self._busy:
            bar.setValue(bar.maximum())

    def _link(self, url: QUrl) -> None:
        s = url.toString()
        if s.startswith("ask:"):
            self.ask(unquote(s[4:]))
        elif s.startswith("src:"):
            _, ti, n = s.split(":")
            t = self.turns[int(ti)]
            if t.answer and 1 <= int(n) <= len(t.answer.sources):
                p = t.answer.sources[int(n) - 1]
                self.open_meeting.emit(p.meeting_id, p.start)
