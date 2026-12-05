# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Draws the reference architecture of Multi-Account Quota Agent (docs/images/architecture.png).

Usage: python docs/images/diagrams/architecture.py [output directory]
The default output directory is docs/images (the parent of this folder). Needs the Python package "diagrams" and Graphviz
(the "dot" and "neato" programs on the PATH).
"""

import os
import sys

from diagrams import Diagram
from diagrams.aws.compute import Lambda
from diagrams.aws.database import Dynamodb
from diagrams.aws.general import User
from diagrams.aws.integration import Eventbridge, SNS
from diagrams.aws.management import Cloudformation, SystemsManagerParameterStore
from diagrams.aws.ml import Bedrock
from diagrams.aws.mobile import APIGateway  # the API Gateway icon of the diagrams package
from diagrams.aws.network import CloudFront
from diagrams.aws.security import IAMRole, Cognito, WAF
from diagrams.aws.storage import S3

NAME = "architecture"
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.makedirs(OUT, exist_ok=True)
INK = "#2b3441"
GREY = "#6b7686"
BLUE = "#1d4e9e"
FONT = "Helvetica"
LBL = 26      # pt  (32 px at dpi 100)
CAP = 24.0    # pt  (28 px)
LH = 43.0     # px line height of a label
W = 2890
H = 1775

GRAPH = {"layout": "neato", "splines": "line", "outputorder": "edgesfirst", "pad": "0.0", "dpi": "100",
         "overlap": "true", "fontname": FONT, "bgcolor": "white"}
NODE = {"fontsize": str(LBL), "fontname": FONT, "fontcolor": INK}
EDGE = {"color": INK, "penwidth": "3.4", "arrowsize": "0.9"}

def at(x, y):
    return "%.3f,%.3f!" % (x / 100.0, (H - y) / 100.0)

with Diagram("", filename=os.path.join(OUT, NAME), show=False, direction="LR", graph_attr=GRAPH, node_attr=NODE, edge_attr=EDGE) as d:
    dot = d.dot
    cnt = [0]

    def uid(p):
        cnt[0] += 1
        return "%s%d" % (p, cnt[0])

    def box(x0, y0, x1, y1, title, pen, fill, tcolor, size=26, pw="2.6"):
        lab = "".join("  " + ln + "\\l" for ln in title)
        dot.node(uid("box"), label="\n" + lab if lab else "", shape="box", style="rounded,filled", fixedsize="true",
                 width="%.3f" % ((x1 - x0) / 100.0), height="%.3f" % ((y1 - y0) / 100.0),
                 pos=at((x0 + x1) / 2, (y0 + y1) / 2), labelloc="t", fontname="Helvetica-Bold",
                 fontsize=str(size), fontcolor=tcolor, color=pen, fillcolor=fill, penwidth=pw, margin="0.15")

    def pt(nid, x, y):
        dot.node(nid, label="", shape="point", width="0.02", pos=at(x, y), style="invis")

    def badge(x, y, n, dia=64, fs=24):
        dot.node(uid("b"), label=n, shape="circle", style="filled", fixedsize="true", width=str(dia / 100.0),
                 height=str(dia / 100.0), fillcolor=INK, fontcolor="white", color="white", penwidth="3",
                 fontsize=str(fs), fontname="Helvetica-Bold", pos=at(x, y))

    def text(s, x, y, size=LBL, color=INK, just="c", bold=False):
        lines = s.split("\n")
        w = max(len(l) for l in lines) * 0.56 * size * 100.0 / 72.0 + 24
        if just in ('l', 'r'):
            y -= 6
        cx = x + w / 2 if just == "l" else (x - w / 2 if just == "r" else x)
        if just == "c":
            lab = "\n".join(lines)
        else:
            lab = "".join(l + "\\" + just for l in lines)
        dot.node(uid("t"), label=lab, shape="plaintext", pos=at(cx, y), fontsize=str(size), fontcolor=color,
                 fixedsize="true", width="%.3f" % (w / 100.0), height="%.3f" % ((len(lines) * LH + 8) / 100.0),
                 margin="0.0", fontname="Helvetica-Bold" if bold else FONT)

    POS = {}

    def pill(x, y, s, w=250):
        lines = s.split("\n")
        dot.node(uid("pill"), label="\n".join(lines), shape="box", style="rounded,filled", fixedsize="true",
                 width=str(w / 100.0), height=str((len(lines) * LH + 40) / 100.0), pos=at(x, y), fillcolor="white",
                 color=GREY, penwidth="2.2", labelloc="c", fontsize=str(CAP), fontcolor=INK, fontname=FONT, margin="0.04")

    def ic(cls, nid, label, x, y, where="below", gap=10, size=LBL):
        cls("", nodeid=nid, pos=at(x, y), width="1.0", height="1.0")
        POS[nid] = (x, y)
        n = label.count("\n") + 1
        if where == "below":
            text(label, x, y + 50 + gap + n * LH / 2, size=size)
        elif where == "above":
            text(label, x, y - 50 - gap - n * LH / 2, size=size)
        elif where == "right":
            text(label, x + 50 + 14, y, just="l", size=size)
        elif where == "left":
            text(label, x - 50 - 14, y, just="r", size=size)

    def route(pts, color=INK, style="solid", head=True, tail=False, pw=None):
        """Polyline through px points; arrowhead at the last point (and at the first when tail)."""
        ids = []
        for (x, y) in pts:
            nid = uid("p")
            pt(nid, x, y)
            ids.append(nid)
        for i in range(len(ids) - 1):
            kw = {}
            if pw:
                kw["penwidth"] = str(pw)
            last = i == len(ids) - 2
            first = i == 0
            ah = "normal" if (head and last) else "none"
            at_ = "normal" if (tail and first) else "none"
            dot.edge(ids[i], ids[i + 1], color=color, style=style, arrowhead=ah, arrowtail=at_,
                     dir="both" if (ah != "none" or at_ != "none") else "none", **kw)

    # ------------------------------------------------------------ geometry
    pt("c0", 0, 0)
    pt("c1", W, H)
    RED = "#c1272d"
    A, B, C, D = 235, 520, 800, 1040
    BS = 498
    BAND = 1510
    XU, XC, XW, XAPI, XAG = 90, 440, 720, 1000, 1310
    XGR, XMO, XS, XO = 1470, 1770, 2060, 2410
    XAU, XEX, XAR = 1520, 1810, 2100
    XSP, XSS, XOR = 1740, 2255, 2640
    XSN = 2200
    LAG = 1140      # agent AssumeRole lane
    LSC = 1920      # scanner AssumeRole lane
    # ------------------------------------------------------------ boundaries
    box(300, 30, 2870, 1235, ["Hub account (one Region)"], "#ed7100", "#ed710012", "#a85300", size=27)
    box(1430, 1295, 1990, 1730, ["Spoke account"], "#7a8594", "#7a859412", "#3d4654", size=25)
    box(2085, 1295, 2870, 1730, ["Organization", "management account", "or delegated administrator"], "#3f8624",
        "#3f862412", "#2b5e18", size=22)
    # ------------------------------------------------------------ nodes
    ic(User, "u", "User", XU, B)
    ic(CloudFront, "cf", "Console\nCloudFront + S3", XC, B)
    ic(Cognito, "cog", "Cognito\nuser pool", XC, C)
    ic(WAF, "waf", "AWS WAF", XW, B)
    ic(APIGateway, "api", "API Gateway\nREST API", XAPI, B)
    ic(Lambda, "ag", "", XAG, B)
    text("Agent function\nStrands agent", XAG, B + 50 + 10 + 43)
    ic(SystemsManagerParameterStore, "ssm", "Parameter Store\nexternal ids", XAPI, A, where="above")
    ic(Dynamodb, "aud", "DynamoDB\naudit table", XAU, A, where="above")
    ic(Lambda, "ex", "Exporter\nfunction", XEX, A, where="above")
    ic(S3, "arc", "S3 audit archive\nObject Lock, SSE-KMS", XAR, A, where="above")
    ic(Dynamodb, "st", "DynamoDB\nstate table", XS, BS, where="above")
    ic(Lambda, "org", "OrgSync function\norganizations only", XO, BS, where="above")
    ic(Bedrock, "gr", "Bedrock guardrail\nfor agent and\nscanner calls", XGR, C)
    ic(Bedrock, "br", "Amazon Bedrock\nModelId", XMO, C)
    ic(Lambda, "sc", "Scanner\nfunction", XS, C)
    ic(Eventbridge, "eb", "EventBridge\nschedules", XO, C)
    ic(SNS, "sns", "Alerts\nAmazon SNS", XSN, D)
    # The role name is broken over two lines at its word boundary, as the OrgReaderRole label below is, so that the
    # label stays inside the spoke account box. One line of it is wider than the box.
    ic(IAMRole, "sp", "MultiAccountQuotaAgent\nSpokeRole\none per monitored account", XSP, BAND, size=CAP)
    ic(IAMRole, "or", "", XOR, BAND)
    text("MultiAccountQuotaAgent\nOrgReaderRole", XOR, BAND + 50 + 10 + 40, size=CAP)
    ic(Cloudformation, "ss", "", XSS, BAND)
    text("Service-managed\nStackSet", XSS, BAND + 50 + 10 + 40, size=CAP)

    # ------------------------------------------------------------ edges
    TR = 240
    route([(XU + 53, B), (XC - 53, B)])
    route([(TR, B), (TR, C), (XC - 53, C)])
    badge(TR, 700, "1")
    route([(XC + 53, B), (XW - 53, B)])
    badge((XC + XW) / 2, B, "1")
    route([(XW + 53, B), (XAPI - 53, B)])
    route([(XAPI + 53, B), (XAG - 53, B)])
    badge(1085, B, "2")
    # authorizer
    route([(XC + 53, C), (880, C), (880, B + 30), (XAPI - 53, B + 30)], style="dotted", color=GREY)
    text("authorizer", XC + 80, C - 34, size=CAP, just="l")
    # external ids
    route([(XAG - 30, B - 53), (XAG - 30, A), (XAPI + 53, A)])
    # model
    route([(XAG + 53, B + 32), (XGR, B + 32), (XGR, C - 53)])
    badge(XGR, 705, "3")
    route([(XGR + 53, C), (XMO - 53, C)])
    # agent <-> state
    route([(XAG + 53, BS), (XS - 53, BS)], head=True, tail=True)
    badge(1660, BS, "8")
    badge(1880, BS, "11")
    text("workloads", 1660, BS + 52, size=CAP)
    text("dashboards", 1880, BS + 52, size=CAP)
    # audit chain
    route([(XAG + 30, B - 53), (XAG + 30, 400), (XAU, 400), (XAU, A + 53)])
    badge(1415, 400, "12")
    route([(XAU + 53, A), (XEX - 53, A)])
    text("stream", (XAU + XEX) / 2, A + 38, size=CAP)
    route([(XEX + 53, A), (XAR - 53, A)])
    # scanner
    route([(XS, C - 53), (XS, BS + 53)])
    badge(XS, 650, "10")
    route([(XS - 53, C), (XMO + 53, C)])
    badge(1915, C - 0, "10")
    route([(XO - 53, C), (XS + 53, C)], style="dashed")
    badge(2325, C, "9")
    text("every 3 hours", 2230, C - 52, size=CAP)
    # alerts
    route([(XS + 53, C + 40), (XSN, C + 40), (XSN, D - 53)], color=RED)
    text("alerts", XSN + 18, 966, size=CAP, just="l", color=RED)
    # org sync
    route([(XO - 53, BS), (XS + 53, BS)])
    badge(2235, BS, "5")
    text("registry", 2235, BS + 52, size=CAP)
    route([(XO, C - 53), (XO, BS + 53)], style="dashed")
    badge(XO, 650, "6")
    text("daily", XO + 42, 650, size=CAP, just="l")
    route([(XO + 53, BS), (XOR, BS), (XOR, BAND - 53)], color=BLUE)
    badge(XOR, 1120, "6")
    text("AssumeRole", XOR - 42, 1120, size=CAP, just="r")
    # assume role from agent and scanner
    route([(XAG - 53, B + 30), (LAG, B + 30), (LAG, BAND), (XSP - 53, BAND)], color=BLUE)
    badge(LAG, 900, "4")
    text("AssumeRole", LAG + 40, BAND - 36, size=CAP, just="l")
    route([(XS - 53, C + 40), (LSC, C + 40), (LSC, 1375), (XSP, 1375), (XSP, BAND - 53)], color=BLUE)
    badge(LSC, 1050, "4")
    # stackset
    route([(XSS - 53, BAND), (XSP + 53, BAND)], style="dotted", color=GREY)
    badge(2037, BAND, "7")

    # ------------------------------------------------------------ key
    box(300, 1295, 1050, 1730, [], "#b8c0cc", "#ffffff00", INK, pw="2")
    rows = (("request or data flow", INK, "solid"), ("start or schedule", INK, "dashed"),
            ("configuration or rollout", GREY, "dotted"), ("AssumeRole", BLUE, "solid"), ("alert", RED, "solid"))
    for i, (t, col, sty) in enumerate(rows):
        yy = 1355 + 58 * i
        route([(335, yy), (445, yy)], color=col, style=sty)
        text(t, 475, yy, size=CAP, just="l")
    badge(390, 1355 + 290, "n", dia=46, fs=18)
    text("step n of How it works", 475, 1645, size=CAP, just="l")
