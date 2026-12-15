#!/usr/bin/env python3
"""Groq API 목 서버 — 로컬에서 generate_webnovel_drafts.py 배선을 검증할 때만 쓴다."""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

SCENE = ("세아는 의자에 앉아 손을 잡았다. " * 40 +
         "\n\n\"건배사는 짧게 할게요.\" 세아가 말했다.\n\n" +
         "노래방 기계가 다음 곡 번호를 세고 있었다.\n") * 1


class H(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        prompt = body["messages"][0]["content"]
        model = body["model"]
        if "JSON 하나만" in prompt or "response_format" in body or "설계만 하라" in prompt:
            if "이번 화를 **장면 3개**로" in prompt:
                content = json.dumps({"scenes": [
                    {"no": 1, "beats": "세아가 결혼식장 앞에서 돌아선다.", "goal": "미련", "tension": "답장",
                     "facts": ["십만 원", "오후 한 시"]},
                    {"no": 2, "beats": "회사 송년회 노래방.", "goal": "이름", "tension": "노래 한 곡",
                     "facts": ["건배사", "2차"]},
                    {"no": 3, "beats": "이모의 마지막 국수.", "goal": "정리", "tension": "다음 화",
                     "facts": ["국수 한 그릇", "새벽 두 시"]},
                ], "ended_facts": ["세아는 결혼식에 가지 않았다"]}, ensure_ascii=False)
            else:
                content = json.dumps({"summary": "세아는 결혼식장 앞에서 돌아섰다.\n이모가 마지막 국수를 끓였다.",
                                      "next_title": "계좌번호",
                                      "next_plan": "십만 원의 행방, 지현의 답장",
                                      "author_note": "이번 화는 돌아서는 하루였습니다."}, ensure_ascii=False)
        else:
            content = SCENE
        out = json.dumps({"choices": [{"message": {"content": content}}],
                          "usage": {"prompt_tokens": 2000, "completion_tokens": 1500}}, ensure_ascii=False)
        data = out.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):  # 조용히
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 80
    HTTPServer(("127.0.0.1", port), H).serve_forever()
