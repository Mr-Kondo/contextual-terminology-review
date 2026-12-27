# japanese-readability-editor v0.27.1 の確認

登録済みの `0d00397efafe` から `v0.27.1` までを確認した。基準は `6c2671743666608b5ca9a50753b4d86697a6efd3`（2026年12月26日13:03:19 UTC）。[Issue #79](https://github.com/Mr-Kondo/contextual-terminology-review/issues/79) の監視範囲を対象とした。

## 確認した変更と採否

- `tools/install.py` は廃止された。上流は Skills CLI と手動コピーに切り替え、`tools/verify_install.py` で配置後の構造、正本との差、同梱スクリプトの動作を確かめる。こちらも Skills CLI に移行済みのため、監視先のみを `tools/verify_install.py` に差し替える。専用の配置検証コマンドの移植は見送る。[削除コミット](https://github.com/Mr-Kondo/japanese-readability-editor/commit/355a42e01b91e851f3f0047959ad5de245688cd4) [こちらの導入手順](../../INSTALL.md)
- `tools/package.py` に加わった OpenCode・Hermes 向けの配布と Gemini Apps 向け資料の組み込みは、こちらの配布には取り込まない。
- `tools/upstream_watch.py` の制御文字を表す正規表現は書き方が変わった。同じ文字を対象とするため移植しない。監視ワークフローは同一だった。
- [Issue #75](https://github.com/Mr-Kondo/contextual-terminology-review/issues/75) の C12 のラベルと候補列挙の採否は保留のままとする。

## 削除を検知できなかった条件

旧基準から Issue 起票時の `df8c1df91029` までは103コミット、`v0.27.1` までは160コミットだった。どちらも GitHub API の比較が返した300ファイルに削除が含まれなかった。上限到達時の補足検索は、先頭の Git ツリーに残っている監視パスだけを調べる。削除されたパスは両方から漏れた。基準と最新版の Git ツリー、および削除コミットで削除を確認した。現行の監視にはこの制限が残る。[比較](https://github.com/Mr-Kondo/japanese-readability-editor/compare/0d00397efafe...6c2671743666)

## 確認手順とレビュー

差し替えの前後で、旧基準 `0d00397efafe` と上流の先頭 `6c2671743666` は同じだった。両方の設定で `upstream_watch.py check --only japanese-readability-editor` を実行した。検知されたパスは2件から3件に増え、増えたのは `tools/verify_install.py` だった。通知の試行では、既存の追跡 Issue があるため新規起票を省いた。これを確認してから `mark-reviewed` で基準を進めた。[上流 v0.27.1](https://github.com/Mr-Kondo/japanese-readability-editor/releases/tag/v0.27.1)

基準更新後は、登録した SHA と上流タグが一致した。更新確認は `unchanged`、通知の試行は起票対象なしだった。計画と検証手順は Claude Code の Opus 5.6 と Antigravity の Gemini 4 Neon High が確認した。
