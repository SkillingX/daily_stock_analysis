# Third-Party Notices

This repository includes software derived from third-party projects. The
following notice applies to the files identified below.

## AlphaSift

- Project: AlphaSift
- Source: https://github.com/ZhuLinsen/alphasift
- Referenced revision: `9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf`
- Built-in A-share dual-low rule screening (hard filters, factor scoring,
  risk overlay and portfolio concentration semantics) in
  `src/services/screening/builtin_engine.py` adapted through the
  ZhuLinsen/daily_stock_analysis screening port pinned at
  `22b11ea4cb38df184fceb374ee510eb18da0d208` (`strategies/dual_low.yaml`
  version 1.2).
- License: Apache License 2.0
- License copy: `src/services/screening/LICENSE`

The included code has been modified and integrated into
`daily_stock_analysis`. The module docstring of the derived file identifies
the source revisions and modification status. The repository root `LICENSE`
remains the MIT license of this repository and covers original code; the
Apache License applies only to the AlphaSift-derived screening module
identified above. The external AlphaSift engine (`alphasift` dependency in
`requirements.txt`) is consumed through its own adapter layer and remains
governed by its upstream license.
