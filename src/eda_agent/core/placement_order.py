# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Order parts so connected ones sit near each other on the grid.

The schematic and PCB emitters place parts on a grid; ordering that grid by
connectivity (a greedy breadth-first walk of the net graph, starting from the
highest-degree part) clusters parts that share nets, which shortens the ratsnest
and makes the generated layout far more usable than arbitrary order.
"""

from __future__ import annotations
