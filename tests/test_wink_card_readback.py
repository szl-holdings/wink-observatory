import json
import unittest
from scripts import wink_card_readback as readback

class CardReadbackTests(unittest.TestCase):
    def test_observe_immutable_candidate_and_mutable_head(self):
        for kind,(namespace,name) in readback.TARGETS.items():
            with self.subTest(kind=kind):
                sha="a"*40
                repo=f"SZLHOLDINGS/{name}"
                meta=f"https://huggingface.co/api/{namespace}/{repo}"
                raw="\r\n".join(["---","title: Example","---",*readback.REVIEWED[kind].values(),readback.SOURCE_REVIEW]).encode()
                response=json.dumps({"id":repo,"private":False,"sha":sha}).encode()
                bodies={meta:response,meta+"/revision/"+sha:response,f"https://huggingface.co/{namespace}/{repo}/raw/{sha}/README.md":raw}
                for revision in (None,sha):
                    result=readback.observe(kind,revision,bodies.__getitem__)
                    self.assertEqual(result["state"],"MATCHED_REVIEWED_WORDING")
                    self.assertEqual(result["revision"],sha)
                self.assertIn("superseded_wording_present",readback.card_findings(kind,raw+b"\n"+readback.SUPERSEDED[kind][0].encode()))
                self.assertIn("missing_source_review",readback.card_findings(kind,raw.replace(readback.SOURCE_REVIEW.encode(),b"")))

    def test_matching_metadata_does_not_substitute_for_prose(self):
        body="---\nfield: "+readback.REVIEWED["space"]["scorer_semantics"]+"\n---\n"
        self.assertIn("missing_scorer_semantics",readback.card_findings("space",body.encode()))

    def test_unknown_or_private_revision_is_unavailable(self):
        sha="a"*40
        for private,actual in [(True,sha),(False,"b"*40)]:
            with self.subTest(private=private,actual=actual):
                result=readback.observe("space",sha,lambda url:json.dumps({"id":"SZLHOLDINGS/wink-observatory","private":private,"sha":actual}).encode())
                self.assertEqual(result["state"],"UNAVAILABLE")
