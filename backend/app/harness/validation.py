from app.harness.exceptions import Stopped


class OutputValidator:
    def validate(self, final, state, executor):
        if set(final.citations) - set(state['evidence']) or (not final.citations and not final.insufficient_evidence):
            raise Stopped('grounding_failure')
        for ref in final.citations:
            executor.verify_reference(ref)
