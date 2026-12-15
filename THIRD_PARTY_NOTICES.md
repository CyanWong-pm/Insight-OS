# Third-party notices

The MIT license in the root of this repository applies to original Insight OS code. Third-party code remains subject to its own copyright and license terms.

## last30days-skill

This project adapts portions of [last30days-skill](https://github.com/mvanhorn/last30days-skill) by Matt Van Horn. The local source used for these adaptations reports version 3.3.2. Adaptations include international source adapters in `src/insight_os/research/lib/intl/`, research planning, entity extraction, clustering, signals, schema, subprocess helpers and model integration under `src/insight_os/research/lib/`, and related test cases. Upstream source paths in comments describe their origin. The following notice accompanies those portions.

~~~text
MIT License

Copyright (c) 2026 Matt Van Horn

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
~~~

## Separately installed software

Python and web dependencies are listed in [pyproject.toml](pyproject.toml), [package.json](web/package.json) and [package-lock.json](web/package-lock.json). They are installed separately. For built distributions, include the notices applicable to the packages actually shipped, including both the Lucide ISC and Feather MIT notices in the installed lucide-react package.

The optional WeWrite integration calls a separately installed renderer. The Xiaohongshu client uses a separately configured HTTP service. This repository does not distribute their implementations, external browser binaries, fonts, account data or captured articles.
