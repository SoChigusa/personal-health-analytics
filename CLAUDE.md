<!-- orchestrator-doc-review:begin -->
## 読者向け文書の確認（ユーザーの常設の方針：スキル orchestrator-doc-review）

AI エージェント（Codex、サブエージェントなど）が読者向けの文書（`.claude/doc-review/config.json` の "documents"）を書いた・直したときは、コミットや納品の前に、オーケストレーター自身がスキル `orchestrator-doc-review` の手順で通読し、用語を一般的な用法にそろえ、独自の語は初出で定義し、内部の作業の言葉を本文から除く。最後に `python3 .claude/doc-review/review_mark.py <doc> --summary "..."` で記録する。記録のない文書のコミットは hook（`.claude/settings.json` → `.claude/doc-review/review_gate.py`）が拒否する。拒否されたら迂回せず、手順を行う。
<!-- orchestrator-doc-review:end -->

## プルリクエストの作成（ユーザーの常設の方針）

ひと区切りついて、ユーザーが Mac や NAS で試す段階になったら、依頼を待たずに作業ブランチから `main` へのプルリクエストを作る。本文は日本語で書く。マージはユーザーが行う。作ったら、そのことと、マージ後に Mac で行う手順を報告する。
