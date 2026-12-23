#!/usr/bin/env python3
"""Actual Pi1.5.2 requested notice: general CLOSED, NEXT turn, ordinary held."""
from pi_tool_launch_notices_e2e import ToolNoticeProbe, base


class RequestedFinishProbe(ToolNoticeProbe):
    REQUESTED_FINISH = True


if __name__ == '__main__':
    base.Probe = RequestedFinishProbe
    base.main(entrypoint=__file__)
