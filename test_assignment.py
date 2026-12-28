"""The slot search against an exhaustive one, and on instances that a careless search would take forever on."""
import random
import time
import unittest
from itertools import product

from gitgud_assignment import Assignment


def exhaustive(pools, costs, limits, used, touched):
    ways = [[(task, code) for task, codes in pool.items() for code in codes if task not in used] for pool in pools]
    for chosen in product(*ways):
        total = set(touched).union(*(costs.get(code, ()) for _, code in chosen))
        if len({task for task, _ in chosen}) == len(chosen) and all(len(total & contests) <= most for contests, most in limits):
            return True
    return False


class AssignmentTests(unittest.TestCase):
    def instance(self, rng):
        """Up to 4 slots, with tasks that have several versions and touch up to two contests, and up to 3 limits."""
        contests, pools, costs = range(rng.randint(1, 6)), [{} for _ in range(rng.randint(1, 4))], {}
        for task in range(rng.randint(1, 9)):
            for version in range(rng.choice([1, 1, 1, 2, 3])):
                code = f"{task}.{version}"
                costs[code] = set(rng.sample(contests, min(len(contests), rng.choice([0, 1, 1, 1, 2]))))
                for pool in pools:
                    if rng.random() < .45:
                        pool.setdefault(task, {})[code] = None
        limits = [({c for c in contests if rng.random() < .8}, rng.randint(0, 3)) for _ in range(rng.randint(0, 3))]
        return pools, costs, limits

    def test_it_agrees_with_an_exhaustive_search(self):
        rng, answers = random.Random(8), []
        for _ in range(2500):
            pools, costs, limits = self.instance(rng)
            plan = Assignment(pools, costs, limits)
            for first in (0, rng.randint(0, len(pools))):  # also halfway, with some tasks taken and some contests touched
                tasks = sorted(set().union(*pools))
                used = set(rng.sample(tasks, min(first, len(tasks))))
                touched = set(rng.sample(range(6), min(first, 2)))
                expected = exhaustive(pools[first:], costs, limits, used, touched)
                self.assertEqual(bool(plan.possible(first, used, touched)), expected or first == len(pools) and not limits,
                                 (pools, costs, limits, first, used, touched))
                answers.append(expected)
        self.assertTrue(500 < sum(answers) < len(answers) - 500)

    def test_proving_that_nothing_fits_is_fast_even_with_many_contests(self):
        """300 contests cover two of eight slots each, so four are needed, and there are over 4 million sets of three."""
        rng, pools, costs = random.Random(3), [{} for _ in range(8)], {}
        for contest in range(300):
            for i, slot in enumerate(rng.sample(range(8), 2)):
                code = f"{contest}.{i}"
                pools[slot][code], costs[code] = {code: None}, {contest}
        started = time.monotonic()
        self.assertFalse(Assignment(pools, costs, [(set(range(300)), 3)]).possible())
        self.assertTrue(Assignment(pools, costs, [(set(range(300)), 4)]).possible())
        # Three contests are enough only if some set of them covers everything: here, none does.
        wide = [{} for _ in range(6)]
        costs = {}
        for contest in range(200):
            for slot in rng.sample(range(5), 3):  # no contest has anything for the last slot but one
                wide[slot][f"{contest}.{slot}"], costs[f"{contest}.{slot}"] = {f"{contest}.{slot}": None}, {contest}
        wide[5]["last"], costs["last"] = {"last": None}, {200, 201}
        self.assertFalse(Assignment(wide, costs, [(set(range(202)), 3)]).possible())
        self.assertTrue(Assignment(wide, costs, [(set(range(202)), 4)]).possible())
        self.assertLess(time.monotonic() - started, 10, "it takes a fraction of a second")


if __name__ == "__main__":
    unittest.main()
