"""Compare two observations of the same dispatch."""
import re


def compare_sample(before, after):
    """Only compare complete identities. Transport reconnections are not new runs."""
    ids = ("runtime", "terminal", "incarnation", "coordinator", "coordinatorInstance",
           "consumerGeneration", "run", "task", "dispatch", "resource", "owner", "requestDigest")
    for sample in (before, after):
        if (not isinstance(sample, dict)
                or not all(type(sample.get(k)) is str and sample[k] for k in ids if k != "consumerGeneration")
                or type(sample.get("consumerGeneration")) is not int or sample["consumerGeneration"] <= 0
                or not re.fullmatch("[0-9a-f]{64}", sample["requestDigest"])
                or sample["owner"] != sample["dispatch"] or sample.get("live") is not True
                or sample.get("ready") is not True or sample.get("exactWorker") is not True):
            return False
    return all(before[k] == after[k] for k in ids)
