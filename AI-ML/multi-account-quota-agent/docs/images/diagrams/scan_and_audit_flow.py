# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Draws the scheduled scan and the audit pipeline of Multi-Account Quota Agent (docs/images/scan-and-audit-flow.png).

Usage: python docs/images/diagrams/scan_and_audit_flow.py [output directory]
The default output directory is docs/images (the parent of this folder). Needs the Python package "diagrams" and Graphviz
(the "dot" and "neato" programs on the PATH).
"""

import os
import sys

from diagrams import Diagram
from diagrams.aws.compute import Lambda
from diagrams.aws.database import Dynamodb
from diagrams.aws.integration import SNS, SQS, Eventbridge
from diagrams.aws.management import Cloudwatch, CloudwatchAlarm
from diagrams.aws.ml import Bedrock
from diagrams.aws.security import IAMRole
from diagrams.aws.storage import S3

NAME = "scan-and-audit-flow"
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.makedirs(OUT, exist_ok=True)
# Scheduled scan and audit pipeline of Multi-Account Quota Agent (drawn with the diagrams package).
# Layout is pinned (neato). All coordinates are pixels of the final image, y grows downward.
W, H = 2300, 1540
DPI = 96
INK = "#232f3e"
RED = "#c7371f"
BLUE = "#1f6fd0"
ORANGE = "#ed7100"
ORANGE_D = "#a8510a"
GRAY = "#6b7787"
FONT = "Helvetica"
FS = 24
EFS = 22

GRAPH = {"layout": "neato", "splines": "line", "outputorder": "edgesfirst", "pad": "0", "dpi": str(DPI),
         "overlap": "true", "fontname": FONT, "bgcolor": "white"}
NODE = {"fontsize": str(FS), "fontname": FONT, "fontcolor": INK}
EDGE = {"color": INK, "penwidth": "3", "arrowsize": "0.9"}


def at(x, y):
    return "%.3f,%.3f!" % (x / DPI, (H - y) / DPI)


def est(s, pt):
    return max(len(t) for t in s.split("\n")) * 0.53 * pt * DPI / 72.0


with Diagram("", filename=os.path.join(OUT, NAME), show=False, direction="LR", graph_attr=GRAPH, node_attr=NODE, edge_attr=EDGE) as d:
    dot = d.dot
    dot.node("c_tl", label="", shape="point", width="0.01", style="invis", pos=at(0, 0))
    dot.node("c_br", label="", shape="point", width="0.01", style="invis", pos=at(W, H))

    def box(nid, x0, y0, x1, y1, title, pen, fill, tcolor, pw="3", style="rounded,filled"):
        dot.node(nid, label=("\n  " + title + "\\l") if title else "", shape="box", style=style,
                 fixedsize="true", width="%.3f" % ((x1 - x0) / DPI), height="%.3f" % ((y1 - y0) / DPI),
                 pos=at((x0 + x1) / 2, (y0 + y1) / 2), labelloc="t", fontname="Helvetica-Bold", fontsize="24",
                 fontcolor=tcolor, color=pen, fillcolor=fill, penwidth=pw, margin="0.2")

    npt = [0]

    def pt(x, y):
        npt[0] += 1
        nid = "p%d" % npt[0]
        dot.node(nid, label="", shape="point", width="0.02", pos=at(x, y), style="invis")
        return nid

    def badge(x, y, n):
        dot.node("b%s_%d" % (n, x), label=n, shape="circle", style="filled", fixedsize="true", width="0.62", height="0.62",
                 fillcolor=INK, fontcolor="white", color="white", penwidth="3", fontsize="22",
                 fontname="Helvetica-Bold", pos=at(x, y))

    def route(pts, color=INK, style="solid", both=False, arrow=True, pw="3"):
        ids = [pt(x, y) for x, y in pts]
        for i in range(len(ids) - 1):
            last = i == len(ids) - 2
            first = i == 0
            kw = {}
            if last and arrow:
                kw["arrowhead"] = "normal"
            else:
                kw["arrowhead"] = "none"
            if first and both:
                kw["dir"] = "both"
                kw["arrowtail"] = "normal"
                if len(ids) == 2 and not arrow:
                    kw["arrowhead"] = "none"
            dot.edge(ids[i], ids[i + 1], color=color, style=style, penwidth=pw, **kw)

    def text(nid, s, x, y, anchor="c", size=FS, color=INK, bold=False):
        lines = s.split("\n")
        w = est(s, size) + 16
        if anchor == "l":
            s = "".join(t + "\\l" for t in lines)
            cx = x + w / 2
        elif anchor == "r":
            s = "".join(t + "\\r" for t in lines)
            cx = x - w / 2
        else:
            cx = x
        h = len(lines) * size * DPI / 72.0 * 1.25
        dot.node(nid, label=s, shape="plaintext", pos=at(cx, y), fontsize=str(size), fontcolor=color,
                 fontname="Helvetica-Bold" if bold else FONT, fixedsize="true", width="%.3f" % (w / DPI),
                 height="%.3f" % (h / DPI), margin="0.0")

    LINE = FS * DPI / 72.0 * 1.25

    def ic(cls, nid, x, y):
        cls("", nodeid=nid, pos=at(x, y), width="1.0", height="1.0")

    def below(nid, s, x, y):
        n = s.count("\n") + 1
        text(nid, s, x, y + 62 + n * LINE / 2)

    def above(nid, s, x, y):
        n = s.count("\n") + 1
        text(nid, s, x, y - 62 - n * LINE / 2)

    def right(nid, s, x, y):
        text(nid, s, x + 66, y, anchor="l")

    # ---- boundaries -------------------------------------------------------------------------------------------
    # The box reaches to 1470 so that the role label beside the icon stays inside it; the key starts at 1620.
    box("spoke", 520, 20, 1470, 262, "Spoke accounts (monitored)", GRAY, "#6b778710", "#3d4654")
    box("hub", 30, 290, 2270, 1510, "Hub account (one Region)", ORANGE, "#ed711010", ORANGE_D, pw="3.5")

    # ---- nodes ------------------------------------------------------------------------------------------------
    SX0, SX1, SY0, SY1 = 560, 1240, 430, 690
    box("scan", SX0, SY0, SX1, SY1, "", INK, "#ffffff", INK, pw="3")
    ic(Lambda, "sc", 650, 560)
    text("sc_h", "Scanner function", 735, 485, anchor="l", bold=True)
    text("sc_t", "union of all workload\nscopes, rotating start,\ntime budget, records\nskipped targets", 735, 585, anchor="l")

    ic(IAMRole, "role", 860, 158)
    right("role_t", "MultiAccountQuotaAgentSpokeRole\nread-only, one per\nmonitored account", 860, 158)

    ic(Eventbridge, "eb", 250, 560)
    below("eb_t", "EventBridge\nschedule", 250, 560)

    ic(Cloudwatch, "rd", 1800, 500)
    right("rd_t", "Service Quotas and\nCloudWatch (hub)", 1800, 500)

    ic(SNS, "sn", 1800, 660)
    right("sn_t", "SNS alert topic", 1800, 660)

    ic(Dynamodb, "st", 640, 960)
    below("st_t", "State table\nsummary, latest,\nand history", 640, 960)
    ic(Bedrock, "br", 1000, 960)
    below("br_t", "Amazon Bedrock\nat most 4 calls\na day (default)", 1000, 960)
    ic(SQS, "dq", 1420, 960)
    above("dq_t", "Dead-letter queues", 1420, 960)
    ic(CloudwatchAlarm, "al", 1800, 960)
    below("al_t", "CloudWatch alarms\nerrors, queue depth,\niterator age, tamper", 1800, 960)

    ic(Lambda, "ag", 250, 1270)
    below("ag_t", "Agent function\n(console API)", 250, 1270)
    ic(Dynamodb, "au", 820, 1270)
    below("au_t", "Audit table\nappend-only, point-in-time\nrecovery, deletion protection", 820, 1270)
    ic(Lambda, "ex", 1420, 1270)
    below("ex_t", "Exporter function", 1420, 1270)
    ic(S3, "s3", 1960, 1270)
    below("s3_t", "Audit archive\nObject Lock, SSE-KMS", 1960, 1270)

    # ---- edges ------------------------------------------------------------------------------------------------
    route([(302, 560), (556, 560)], style="dashed")                       # trigger
    route([(860, SY0), (860, 212)], color=BLUE)                            # AssumeRole
    route([(SX1, 500), (1748, 500)], both=True)                            # reads / metrics
    route([(SX1, 660), (1748, 660)])                                       # findings to SNS
    route([(640, SY1), (640, 908)])                                        # state
    route([(1000, SY1), (1000, 908)], both=True)                           # bedrock
    route([(820, SY1), (820, 1216)])                                       # scan events
    route([(1200, SY1), (1200, 960), (1368, 960)], color=RED)              # scanner dlq
    route([(592, 960), (250, 960), (250, 1216)])                           # console reads
    route([(302, 1270), (768, 1270)])                                      # audit event
    route([(872, 1270), (1368, 1270)])                                     # stream
    route([(1472, 1270), (1908, 1270)])                                    # archive
    route([(1420, 1216), (1420, 1008)], color=RED)                         # exporter dlq
    route([(1472, 960), (1748, 960)], color=RED)                           # dlq alarms
    route([(1800, 912), (1800, 714)], color=RED)                           # alarms sns

    # ---- edge labels ------------------------------------------------------------------------------------------
    text("l_trig", "every 3 hours", 430, 505, size=22)
    text("l_assume", "AssumeRole", 880, 370, anchor="l", size=22, color=BLUE)
    text("l_rd", "quotas and usage in,\nscan metrics out", 1495, 440, size=22)
    text("l_sns", "new findings\nand summary", 1495, 610, size=22)
    text("l_wl", "per workload", 620, 745, anchor="r", size=22)
    text("l_br", "summarize\nnew findings", 1018, 760, anchor="l", size=22)
    text("l_ev", "scan\nevents", 838, 760, anchor="l", size=22)
    text("l_fl", "failed runs", 1218, 770, anchor="l", size=22, color=RED)
    text("l_rs", "reads snapshots", 420, 893, size=22)
    text("l_ae", "audit event for\neach action", 535, 1188, size=22)
    text("l_stream", "stream", 1120, 1212, size=22)
    text("l_json", "JSON Lines", 1690, 1225, size=22)
    text("l_fb", "failed\nbatches", 1400, 1120, anchor="r", size=22, color=RED)
    text("l_qd", "queue depth", 1610, 1000, size=22, color=RED)
    text("l_nt", "alarm\nnotifications", 1820, 812, anchor="l", size=22, color=RED)

    for x, y, n in ((430, 560, "9"), (640, 835, "10"), (420, 960, "11"), (535, 1270, "12"), (1120, 1270, "12")):
        badge(x, y, n)

    # ---- key ----------------------------------------------------------------------------------------------------
    KX, KY = 1640, 62
    box("key", KX - 20, KY - 34, 2270, 240, "", "#c3c9d1", "#ffffff00", INK, pw="2")
    for i, (txt, col, sty) in enumerate((("data flow", INK, "solid"), ("trigger", INK, "dashed"),
                                         ("AssumeRole", BLUE, "solid"), ("failure, alarm", RED, "solid"))):
        yy = KY + 46 * i
        route([(KX + 10, yy), (KX + 110, yy)], color=col, style=sty)
        text("kt%d" % i, txt, KX + 150, yy, anchor="l", size=20)
