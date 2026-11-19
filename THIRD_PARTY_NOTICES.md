# Third-party notices

docs-agent-score is an independent project. It isn't affiliated with or endorsed by the authors of the works below.

## Agent-Friendly Documentation Spec

- **Work:** [Agent-Friendly Documentation Spec](https://github.com/agent-ecosystem/agent-docs-spec), version 0.6.0 (2026-09-13)
- **Author:** Dachary Carey and community contributors
- **License:** [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/)

**What we use, and how it was changed:** many check IDs (for example `llms-txt-size`, `llms-txt-coverage`, `cache-header-hygiene`), their pass/warn/fail thresholds, and some fix guidance in `gen_fix_prompt.py` are adapted from the spec. We implement a subset of the spec's checks, measure some of them differently (in a real browser through Browserless), add checks the spec doesn't define, and reworded and combined the guidance. The spec authors haven't reviewed or endorsed these changes.

## afdocs

- **Work:** [AFDocs](https://afdocs.dev) ([source](https://github.com/agent-ecosystem/afdocs)), the spec's reference implementation
- **License:** MIT

The list of non-documentation paths in `NON_DOC_PATHS` (`docs_agent_score.py`) and some fix guidance in `gen_fix_prompt.py` are adapted from afdocs.

```
MIT License

Copyright (c) 2026 Dachary Carey

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
