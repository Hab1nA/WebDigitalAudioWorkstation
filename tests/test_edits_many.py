"""POST /edits/many: the ops in order, each parsed and pushed on its own; a malformed op or one the edit log refuses
is reported and the rest still apply."""
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from drumscribe.ui import server


class EditsManyTests(unittest.TestCase):
    def test_ops_apply_in_order_and_failures_are_reported(self):
        pushed = []

        def push(d, req):
            if req.t == 3.0:
                raise HTTPException(400, "refused")
            pushed.append((req.op, req.t, req.prior))

        req = server.Ops.model_validate({"ops": [
            {"op": "delete", "t": 1.0, "family": "snare", "label": "snare"},
            {"op": "marker", "name": "A"},  # no t: not an op
            {"op": "label", "t": 3.0, "family": "snare", "label": "rimshot"},  # the edit log says no
            {"op": "label", "t": 2.0, "family": "hihat", "from": "hh_closed", "label": "hh_open"}]})
        with mock.patch.object(server, "_song_dir", lambda s: Path("/song")), \
             mock.patch.object(server, "_push_op", push), \
             mock.patch.object(server.data, "song_payload", lambda d: {"id": "song"}):
            out = server.add_edits("song", req)
        self.assertEqual(pushed, [("delete", 1.0, None), ("label", 2.0, "hh_closed")])
        self.assertEqual(out, {"id": "song", "edit_errors": ["marker: t Field required", "refused"]})


if __name__ == "__main__":
    unittest.main()
