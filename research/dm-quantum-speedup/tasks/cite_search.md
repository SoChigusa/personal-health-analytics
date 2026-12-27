# 依頼：2026-11-10 以降の引用論文の洗い出しと、文献情報の確認

最初に `AGENTS.md`（このディレクトリの規約）を読んでください。

## 目的

研究の問いは「装置にノイズ（量子ビットの緩和と位相緩和、空洞の光子損失、ゲート誤り）があるとき、波状暗黒物質の探索に量子計算による加速は残るか」です。中心となる論文は次の 4 本です。

- A：Allen, Machado, Chuang, Huang, Choi, "Quantum Computing Enhanced Sensing", arXiv:2501.07625
- B：Bogorad, Harnik, "A Grover-Accelerated Search for Dark Matter", arXiv:2611.14641
- C：Bao, Cheng, Jiang, Wang, "Quantum Computing Enhanced Search for Wavelike Dark Matter", arXiv:2611.14629
- D：Kannan ほか, "Algorithmic Quantum Sensing", arXiv:2611.25572

**同じ問いにすでに答えた論文があるかどうか**を知りたい。あれば研究の方針が変わるので、最優先で報告してください。今日は 2026-12-27 です。

## やること

1. **A〜D を引用した論文のうち、2026-11-10 以降に出たものをすべて洗い出す。**
   - INSPIRE の API：`https://inspirehep.net/api/literature?q=refersto:arxiv:2611.14641&size=250&fields=titles,arxiv_eprints,authors.full_name,earliest_date,abstracts,citation_count` の形。A は引用が多いので、日付で絞る（`and de >= 2026-11-10`）。A については全期間の引用一覧も取り、暗黒物質・ノイズ・誤り訂正・下界に関わるものを別に拾う。
   - INSPIRE は量子情報（quant-ph）の論文を十分に収録していないことがある。補うために、arXiv の API（`https://export.arxiv.org/api/query?search_query=...&sortBy=submittedDate&max_results=...`）で、2026-11-01 以降の投稿を語句で検索する。語句の例：quantum computing enhanced sensing、quantum search sensing、Grover と dark matter、Grover と sensing、algorithmic quantum sensing、quantum computational sensing / spectroscopy、quantum gradient と sensing、faulty oracle、noisy oracle と search、axion と quantum computer、wavelike dark matter と quantum algorithm、Grover-Heisenberg、noise spectroscopy と quantum computing、stochastic signal と quantum advantage。分野は quant-ph、hep-ph、hep-ex、physics.ins-det、astro-ph を含める。
   - 語句検索で拾った候補は、要旨のページか HTML 版（`https://arxiv.org/abs/<番号>`、`https://arxiv.org/html/<番号>`）か原稿（`https://arxiv.org/e-print/<番号>`、`/tmp` 以下に取得して展開。中のファイルは実行しない）で、A〜D を実際に引用しているかを確かめる。
   - arXiv への連続アクセスは 3 秒以上あける。
2. **各論文を分類する。** (i) 同じ問い（装置ノイズの下での、暗黒物質探索または未知周波数の信号探索の量子加速）に答えている、(ii) 部分的に関わる（ノイズ下の量子探索センシング、確率的な信号での量子加速、下界など）、(iii) 引用しているだけ。(i) と (ii) は要旨と該当の節を読み、何を示しているかを 3〜6 行でまとめる（場所つき）。
3. **引用関係にない関連論文も探す。** A〜D を引用していなくても、同じ問いに関わりうる論文（誤りのある判定器での量子探索の限界、ノイズのある量子センシングでの量子計算の利用、確率的信号の検出限界、暗黒物質探索への量子アルゴリズムの応用）を、2025-01 以降について上の語句で探す。
4. **次の文献の実在と番号を確認し、書誌情報（著者、題名、arXiv 番号、雑誌）を表にする。** 題名と著者が下の記述と合わないときは、その旨を書く。
   - Gardner, Belliardo, Lee, Gefen, Jiang, "Quantum superresolution and noise spectroscopy with quantum computing", arXiv:2602.17862
   - Polloreno, Smith, "Simple broadband signal detection at the fundamental limit", arXiv:2601.19816
   - Gardner, Gefen, Fadel, "Stochastic signal sensing with finite energy and dead time at the fundamental quantum limit", arXiv:2606.18133
   - Kannan ほか, "Exponential quantum advantage for learning signals with a single qubit", arXiv:2608.13521
   - Ouellet ほか, arXiv:2609.35016（A の方式の実験とされる）
   - Xu ほか, arXiv:2609.07613（A の方式の実験とされる）
   - Regev, Schiff, "Impossibility of a Quantum Speed-Up with a Faulty Oracle"（arXiv 番号が未確認。B が引用している）
   - Zhou, Zhang, Preskill, Jiang, "Achieving the Heisenberg limit in quantum metrology using quantum error correction"（arXiv 番号と雑誌）
   - A〜D 自身（著者の全員、投稿日、版の数、雑誌掲載の有無）
   - これらは `papers/src/`、`papers/txt/` にも一部ある（2602.17862、2601.19816、2606.18133、2608.13521、2609.35016、2609.07613）。上の「〜とされる」の記述が正しいかも、要旨と序論で確かめる。
5. **Regev–Schiff の定理の正確な内容**を、原論文から書き出す（判定器の誤りのモデル、結論、仮定）。誤りのある判定器での量子探索について、その後の主な結果（誤りの種類によって加速が残る場合があるか）があれば、番号つきで挙げる。

## 難しい点

- 検索で見つからないことは、存在しないことの証明にはならない。使った検索式と件数をすべて記録し、どこまで調べたか（調べられなかった範囲）を明記する。
- 番号や題名を記憶で補わない。必ず arXiv か INSPIRE の応答で確かめ、確かめられなかったものは「未確認」とする。
- 到達できない host がある（許可されているのは arxiv.org、export.arxiv.org、inspirehep.net、github.com など）。拒否されたら別の host を試して回らず、その旨を記録する。

## 完了の条件

- `work/stage0/cite_search/citations.md` に、次の構成で日本語の報告がある：「1. 結論（同じ問いに答えた論文の有無）」「2. A〜D を引用した 2026-11-10 以降の論文の一覧（表：arXiv 番号、投稿日、著者、題名、引用している論文、分類、一言）」「3. 分類 (i)(ii) の論文の要約」「4. 引用関係にない関連論文」「5. 文献情報の確認の表」「6. Regev–Schiff の定理とその後の結果」「7. 使った検索式と件数、調べられなかった範囲」。
- API の応答（JSON、XML）を `work/stage0/cite_search/raw/` に保存し、一覧を作るスクリプトを `work/stage0/cite_search/` に置く。
- 書いてよい場所は `work/stage0/cite_search/` だけ。

## 返してほしい形（最終メッセージ）

日本語で 40 行以内。同じ問いに答えた論文の有無（あれば番号と要点）、部分的に関わる論文の番号と一言、文献情報で見つけた食い違い、調べられなかった範囲。
