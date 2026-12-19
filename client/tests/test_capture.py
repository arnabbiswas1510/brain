import json
import tempfile
import unittest
from pathlib import Path

from brain_journal.capture import parse_copilot, parse_claude


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "events.jsonl"

    def write_events(self, rows):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return self.path

    def event(self, kind, data, identity):
        return {"type": kind, "data": data, "id": identity, "timestamp": "2026-12-15T03:00:00Z"}

    def test_copilot_keeps_ide_human_ignores_child_and_reasoning(self):
        rows = [
            self.event("session.start", {"sessionId": "s", "context": {"cwd": str(self.path.parent)}}, "s"),
            self.event("user.message", {"content": "Real question", "parentAgentTaskId": "ide-task",
                                       "interactionId": "i"}, "u"),
            self.event("user.message", {"content": '<skill-context name="debug">injected</skill-context>'}, "skill"),
            self.event("tool.execution_start", {"toolName": "task", "arguments": {"prompt": "Agent-only task"}}, "tool"),
            self.event("user.message", {"content": "Agent-only task", "interactionId": "child"}, "child"),
            self.event("assistant.message", {"content": "Child result", "interactionId": "child"}, "ca"),
            self.event("assistant.turn_start", {"turnId": "t", "interactionId": "i"}, "ts"),
            self.event("assistant.message", {"content": "Comment", "phase": "commentary",
                                             "interactionId": "i", "reasoningText": "private analysis"}, "a0"),
            self.event("assistant.message", {"content": "Final answer", "phase": "final_answer",
                                             "interactionId": "i", "turnId": "t"}, "a"),
            self.event("assistant.turn_end", {"turnId": "t"}, "te"),
        ]
        scan = parse_copilot(self.write_events(rows))
        self.assertEqual(len(scan.conversations), 1)
        self.assertEqual(scan.conversations[0].answers, ("Final answer",))
        self.assertTrue(scan.conversations[0].complete)
        self.assertEqual(scan.counts["ignored_delegated_prompt"], 1)

    def test_partial_json_and_unfinished_turn_are_not_completed(self):
        path = self.write_events([
            self.event("session.start", {"sessionId": "s", "context": {}}, "s"),
            self.event("user.message", {"content": "Question"}, "u"),
        ])
        with path.open("a") as stream:
            stream.write('{"partial":')
        scan = parse_copilot(path)
        self.assertFalse(scan.conversations[0].complete)
        self.assertEqual(scan.counts["deferred_partial_line"], 1)

    def test_claude_ignores_tools_thinking_sidechains(self):
        common = {"sessionId": "s", "timestamp": "2026-12-15T03:00:00Z", "cwd": str(self.path.parent)}
        rows = [
            {**common, "type": "user", "uuid": "u",
             "message": {"role": "user", "content": [{"type": "text", "text": "Question"}]}},
            {**common, "type": "assistant", "uuid": "a", "message": {
                "role": "assistant", "stop_reason": "end_turn", "content": [
                    {"type": "thinking", "thinking": "private reasoning"},
                    {"type": "text", "text": "Answer"}]}},
            {**common, "type": "user", "uuid": "tool", "message": {
                "role": "user", "content": [{"type": "tool_result", "content": "not conversation"}]}},
            {**common, "type": "user", "uuid": "side", "isSidechain": True,
             "message": {"role": "user", "content": "agent task"}},
        ]
        scan = parse_claude(self.write_events(rows))
        self.assertEqual(len(scan.conversations), 1)
        self.assertEqual(scan.conversations[0].answers, ("Answer",))
        self.assertTrue(scan.conversations[0].complete)


if __name__ == "__main__":
    unittest.main()
