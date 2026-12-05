# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Builds docs/images/accounts-and-organizations.png: how the Multi-Account Quota Agent hub account reaches the monitored
accounts. Pattern A is one account registered by account id. Patterns B and C are an AWS organization registered
by organization id: B keeps the organization reader role and the service-managed StackSet in the management account,
C in a delegated administrator account. The StackSet rolls the spoke role out to the member accounts.

Usage: python docs/images/diagrams/accounts_and_organizations.py [output directory]
The default output directory is docs/images (the parent of this folder). Needs the Python package "diagrams" and Graphviz
(the "dot" and "neato" programs on the PATH). The nodes sit at fixed positions, so the layout engine is neato.
"""

import os
import sys

from diagrams import Diagram, Edge, Node
from diagrams.aws.compute import LambdaFunction
from diagrams.aws.management import CloudformationStack, Organizations, OrganizationsAccount, SystemsManagerParameterStore
from diagrams.aws.security import IAMRole

OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.makedirs(OUT_DIR, exist_ok=True)

# ---------- constants (pixels at 96 dpi; fonts in points) ----------
FONT = "Helvetica"
INK = "#232F3E"
GREY = "#5F6B7A"
BLUE = "#0972D3"
ORANGE = "#ED7100"
PURPLE = "#8C4FFF"
ACCT = "#7D8998"
NF = 28
EF = 28
KF = 24
ICON = 100
LH = 45
CW = NF * 96 / 72 * 0.52
H = 1400
PEN = 3.4

def P(x, y):
    return "%.4f,%.4f!" % (x / 96.0, (H - y) / 96.0)

def pts(px):
    return int(round(px * 0.75))

def dot(x, y, color=None):
    if color:
        w = PEN * 96 / 72 / 96.0 * 1.0
        return Node("", shape="circle", image="", width="%.4f" % w, height="%.4f" % w, fixedsize="true", style="filled",
                    fillcolor=color, color=color, penwidth="0", pos=P(x, y))
    return Node("", shape="point", image="", width="0.01", height="0.01", pos=P(x, y), style="invis")

_probes = {}
def ico(cls):
    if cls not in _probes:
        _probes[cls] = cls("", style="invis", shape="point", width="0.01", height="0.01", image="", pos=P(3, 3))._load_icon()
    return _probes[cls]

def inode(cls, label, cx, cy):
    lines = label.split("\n")
    lw = int(max(len(t) for t in lines) * CW + 14)
    tw = max(lw, ICON + 20)
    side = (tw - ICON) // 2
    lh = 6 + LH * len(lines)
    h = ('<<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0">'
         '<TR><TD WIDTH="%d" HEIGHT="%d" FIXEDSIZE="TRUE"></TD><TD PORT="i" WIDTH="%d" HEIGHT="%d" FIXEDSIZE="TRUE"><IMG SRC="%s" SCALE="TRUE"/></TD><TD WIDTH="%d" HEIGHT="%d" FIXEDSIZE="TRUE"></TD></TR>'
         '<TR><TD COLSPAN="3" WIDTH="%d" HEIGHT="%d" FIXEDSIZE="TRUE" VALIGN="TOP"><FONT POINT-SIZE="%d" COLOR="%s">%s</FONT></TD></TR></TABLE>>') % (
        pts(side), pts(ICON), pts(ICON), pts(ICON), ico(cls), pts(side), pts(ICON), pts(2 * side + ICON), pts(lh), NF, INK, "<BR/>".join(lines))
    return Node(h, shape="plaintext", image="", margin="0", width="0.1", height="0.1", labelloc="c", pos=P(cx, cy + lh / 2.0))

def box(x0, y0, x1, y1, title, color, fill, pen=2.6, tsize=NF, tcolor=INK, icon=None):
    w, h = x1 - x0, y1 - y0
    t = ('<FONT POINT-SIZE="%d" COLOR="%s">%s</FONT>' % (tsize, tcolor, title)) if title else '&#160;'
    if icon:
        t = ('<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0"><TR><TD WIDTH="%d" HEIGHT="%d" FIXEDSIZE="TRUE"><IMG SRC="%s" SCALE="TRUE"/></TD><TD>&#160;&#160;</TD><TD>%s</TD></TR></TABLE>' % (pts(48), pts(48), ico(icon), t))
    lab = ('<<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0" WIDTH="%d" HEIGHT="%d" FIXEDSIZE="TRUE"><TR><TD ALIGN="LEFT" VALIGN="TOP" CELLPADDING="%d">%s</TD></TR></TABLE>>') % (pts(w - 8), pts(h - 8), pts(14), t)
    return Node(lab, shape="box", style="rounded,filled", fillcolor=fill, color=color, penwidth=str(pen), fixedsize="true",
                width="%.4f" % (w / 96.0), height="%.4f" % (h / 96.0), image="", margin="0", labelloc="c", pos=P((x0 + x1) / 2.0, (y0 + y1) / 2.0))

def caption(text, x, y, align="l", size=EF, color=INK, w=None):
    lines = text.split("\n")
    est = max(len(t) for t in lines) * size * 96 / 72 * 0.52 + 16
    w = w or est
    al = {"l": "LEFT", "r": "RIGHT", "c": "CENTER"}[align]
    cx = x + w / 2 if align == "l" else (x - w / 2 if align == "r" else x)
    return Node('<<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0" WIDTH="%d" FIXEDSIZE="TRUE"><TR><TD ALIGN="%s"><FONT POINT-SIZE="%d" COLOR="%s">%s</FONT></TD></TR></TABLE>>' % (
        pts(w), al, size, color, ("<BR ALIGN=\"%s\"/>" % al).join(lines)),
        shape="plaintext", image="", margin="0", width="0.1", height="0.1", labelloc="c", pos=P(cx, y))

def seg(a, b, color=GREY, style="solid", head=False, tp=None, hp=None):
    kw = {"color": color, "penwidth": str(PEN), "arrowsize": "1.1", "style": style}
    kw["arrowhead"] = "normal" if head else "none"
    if tp: kw["tailport"] = tp
    if hp: kw["headport"] = hp
    a >> Edge(**kw) >> b

def badge(n, x, y, color=BLUE, d=0.62):
    return Node(str(n), shape="circle", image="", width=str(d), height=str(d), fixedsize="true", style="filled", fillcolor=color,
                color="white", penwidth="2", fontcolor="white", fontname="Helvetica-Bold", fontsize="26", pos=P(x, y))

GA = {"pad": "0.35", "splines": "line", "dpi": "96", "outputorder": "nodesfirst", "overlap": "true", "bgcolor": "white",
      "fontname": FONT, "label": ""}
NA = {"fontname": FONT, "fontsize": str(NF), "fontcolor": INK}
EA = {"fontname": FONT, "fontsize": str(EF)}

# ---------- geometry (px) ----------
BL = 1026
BW = 940
BR = BL + BW
CX_L = BL + 265
CX_R = BL + 685
XD = CX_R + 231    # role-creation lane, right of the StackSet label and left of the account box
XT = 885           # blue trunk
XB = 940           # badge column
B_TOP, B_H = 185, 285
M_TOP, M_H = 560, 245
C_TOP, C_H = 895, 285
YB = B_TOP + 112
YM = M_TOP + 112
YC = C_TOP + 112
FX0, FX1 = 380, 740          # roles frame
FY0, FY1 = YM - 245, YM + 245
HUB_X1 = 815
HUB_Y0, HUB_Y1 = FY0 - 90, FY1 + 40
A_TOP, A_H = HUB_Y1 + 70, 245
YA = A_TOP + 112
AX = (FX0 + FX1) // 2

with Diagram("accounts-and-organizations", filename=os.path.join(OUT_DIR, "accounts-and-organizations"), show=False,
             direction="LR", graph_attr=GA, node_attr=NA, edge_attr=EA) as d:
    d.dot.engine = "neato"
    # boundaries
    box(0, HUB_Y0, HUB_X1, HUB_Y1, "Hub account (one Region)", ORANGE, "#FFF4E8", pen=3.6, icon=OrganizationsAccount)
    box(FX0, FY0, FX1, FY1, "Hub roles", GREY, "white", pen=2.6)
    box(0, A_TOP, HUB_X1, A_TOP + A_H, "A  Single account,<BR ALIGN=\"LEFT\"/>by account id", ACCT, "white", icon=OrganizationsAccount)
    box(990, B_TOP - 80, BR + 36, C_TOP + C_H + 30, "AWS organization, by organization id", PURPLE, "#F6F0FF", pen=3.2, icon=Organizations)
    box(BL, B_TOP, BR, B_TOP + B_H, "B  Read from the management account", ACCT, "white", icon=OrganizationsAccount)
    box(BL, M_TOP, BR, M_TOP + M_H, "Member accounts in the OUs you choose", ACCT, "white", icon=OrganizationsAccount)
    box(BL, C_TOP, BR, C_TOP + C_H, "C  Read from a delegated administrator", ACCT, "white", icon=OrganizationsAccount)

    # hub nodes
    ya_ = FY0 + 125
    ys_ = FY0 + 360
    agent = inode(IAMRole, "Agent role", AX, ya_)
    scanner = inode(IAMRole, "Scanner role", AX, ys_)
    ssm = inode(SystemsManagerParameterStore, "External ids\nParameter Store", 170, ya_)
    orgsync = inode(LambdaFunction, "OrgSync\nLambda function", 170, ys_)
    # right side nodes
    a_s = inode(IAMRole, "MultiAccountQuotaAgent\nSpokeRole", AX, YA)
    b_r = inode(IAMRole, "MultiAccountQuotaAgent\nOrgReaderRole", CX_L, YB)
    b_ss = inode(CloudformationStack, "StackSet\nMultiAccountQuotaAgent-\nSpoke", CX_R, YB)
    m_s = inode(IAMRole, "MultiAccountQuotaAgent\nSpokeRole", CX_L, YM)
    c_r = inode(IAMRole, "MultiAccountQuotaAgent\nOrgReaderRole", CX_L, YC)
    c_ss = inode(CloudformationStack, "StackSet\nMultiAccountQuotaAgent-\nSpoke", CX_R, YC)

    # hub: reads and runs as
    t1 = dot(FX0, ya_, GREY)
    seg(t1, ssm, GREY, head=True, hp="i:e")
    seg(orgsync, scanner, GREY, "dashed", head=True, tp="i:e", hp="i:w")
    caption("reads", 305, ya_ - 38, "c")
    caption("runs as", 305, ys_ - 38, "c")

    # blue: roles frame -> pattern A (down), comb to B, M, C (right)
    sa = dot(AX, FY1, BLUE)
    ba = badge(4, AX, (HUB_Y1 + A_TOP) / 2.0 + 4)
    seg(sa, ba, BLUE)
    seg(ba, a_s, BLUE, head=True, hp="i:n")
    src = dot(FX1, YM, BLUE)
    J = dot(XT, YM, BLUE)
    seg(src, J, BLUE)
    for n, (y, node) in ((6, (YB, b_r)), (4, (YM, m_s)), (6, (YC, c_r))):
        if y == YM:
            v = J
        else:
            v = dot(XT, y, BLUE)
            seg(J, v, BLUE)
        b = badge(n, XB, y)
        seg(v, b, BLUE)
        seg(b, node, BLUE, head=True, hp="i:w")

    # StackSets create the role in the member accounts
    for ss, y, ytarget in ((b_ss, YB, M_TOP), (c_ss, YC, M_TOP + M_H)):
        bx = (CX_R + 50 + XD) / 2.0
        corner = dot(XD, y, GREY)
        bd = badge(7, bx, y, GREY)
        seg(ss, bd, GREY, "dashed", tp="i:e")
        seg(bd, corner, GREY, "dashed")
        end = dot(XD, ytarget)
        seg(corner, end, GREY, "dashed", head=True)
    caption("Role created by\nStackSet of B or C", XD - 28, YM, "r")

    # key
    box(0, 40, HUB_X1, 292, "", ACCT, "white", pen=1.8)
    ky = 86
    seg(dot(24, ky), dot(140, ky), BLUE, head=True)
    caption("AssumeRole with ExternalId\nsession tags qs-actor, qs-correlation", 170, ky, "l", KF)
    seg(dot(24, ky + 66), dot(140, ky + 66), GREY, head=True)
    caption("Reads data", 170, ky + 66, "l", KF)
    seg(dot(24, ky + 116), dot(140, ky + 116), GREY, "dashed", head=True)
    caption("Runs as, creates the role", 170, ky + 116, "l", KF)
    badge(4, 87, ky + 168, BLUE, 0.45)
    caption("Step in How it works", 170, ky + 168, "l", KF)
