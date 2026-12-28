"""Give every slot of a mashup a task of its own, without touching more contests than allowed.

The limits couple the slots: three problems of one contest touch it once, and a task that two divisions share touches both. A pick that
is fine by itself can then leave a later slot with nothing, so `Assignment` says whether the rest can still be filled after each pick.

The answer is exact. Without limits it is bipartite matching. With them it contains set cover, so the search can take exponential time
in the number of slots (at most 26, usually 3 to 6), but it has no cutoff that could pass for "impossible". What keeps it short:
- It touches a contest only for slots that can't all be filled otherwise (those that the augmenting paths of an empty slot reach).
- It drops a branch when the contests that would help most, taken together, fill too few slots. This is safe because the size of a
  matching is submodular in its items: a contest never helps more later than it does now.
- Tasks that fit the same slots and touch the same contests count as one kind, and a contest that offers no more than one that already
  failed is skipped.
"""

from collections import Counter


def can_fill(pools, used):
    """Bipartite matching avoids stranding a narrower slot when rating bands overlap.
    A task has capacity one, even when both divisions or several versions are in the catalog."""
    assigned = {}

    def place(slot, visited):
        for task in pools[slot]:
            if task in used or task in visited:
                continue
            visited.add(task)
            if task not in assigned or place(assigned[task], visited):
                assigned[task] = slot
                return True
        return False

    return all(place(slot, set()) for slot in range(len(pools)))


# Below, a set of slots or of contests is an int with one bit for each, and an item is the set of slots that a task fits.

def bits(mask):
    while mask:
        yield mask & -mask
        mask &= mask - 1


def place(items, holder, slot, visited):
    """Give `slot` an item, moving other slots to another one if needed. Without success, `visited` has every item within reach."""
    for i, fits in enumerate(items):
        if fits & slot and i not in visited:
            visited.add(i)
            if i not in holder or place(items, holder, holder[i], visited):
                holder[i] = slot
                return True
    return False


def capped(kinds):
    """The items of a {slots that they fit: how many} counter, leaving out those that could never all be used."""
    return [slots for slots, count in kinds.items() for _ in range(min(count, slots.bit_count()))]


class Assignment:
    """`pools` has {task: {code: problem}} for each slot, `costs` {code: contests that it touches} (nothing if missing) and `limits`
    pairs of some contests and how many of them can be touched. Only contests in `limits` matter."""

    def __init__(self, pools, costs, limits):
        self.pools = pools
        self.bit = {c: 1 << i for i, c in enumerate(sorted(set().union(*(contests for contests, _ in limits))))}
        self.limits = [(self.mask(contests), most) for contests, most in limits]
        self.answers = {}
        self.kinds = {}  # task -> its kind: ((contests that it touches, slots that it fits), ...), one for each way to take it
        if limits:
            ways = {}
            for i, pool in enumerate(pools):
                for task, codes in pool.items():
                    for code in codes:
                        cost = self.mask(costs.get(code, ()))
                        if self.allowed(cost):
                            slots = ways.setdefault(task, {})
                            slots[cost] = slots.get(cost, 0) | 1 << i
            self.kinds = {task: tuple(sorted(slots.items())) for task, slots in ways.items()}
        self.count = Counter(self.kinds.values())

    def mask(self, contests):
        return sum(self.bit.get(c, 0) for c in contests)

    def allowed(self, touched):
        return all((touched & contests).bit_count() <= most for contests, most in self.limits)

    def possible(self, first=0, used=(), touched=()):
        """Whether each slot from `first` on can have a task that isn't in `used`, when `touched` are the contests touched so far."""
        if not self.limits:
            return can_fill(self.pools[first:], used)
        start, taken = self.mask(touched), Counter(self.kinds.get(task) for task in used)
        question = first, start, frozenset(taken.items())
        if question not in self.answers:
            self.answers[question] = self.allowed(start) and Search(self, first, taken).finish(start)
        return self.answers[question]


class Search:
    """One question to an Assignment: the slots from `first` on, without the tasks taken already."""

    def __init__(self, plan, first, taken):
        self.limits, self.allowed = plan.limits, plan.allowed
        self.slots = (1 << len(plan.pools)) - (1 << first)
        self.kinds = [(kind, count) for kind, count in (plan.count - taken).items() if any(fits & self.slots for _, fits in kind)]
        self.offers = {}  # contest -> what it could add: an item for each way to take a task that touches it
        self.own = {}     # contest -> the part of that which needs no other contest and isn't there without it
        shared = set()    # contests with more than that
        for kind, count in self.kinds:
            for cost, fits in kind:
                for contest in bits(cost):
                    self.offers.setdefault(contest, Counter())[fits & self.slots] += count
                    if cost == contest and len(kind) == 1:
                        self.own.setdefault(contest, Counter())[fits & self.slots] += count
                    else:
                        shared.add(contest)
        self.replaceable = self.own.keys() - shared
        self.dead = []  # touching all of these contests is known to lead nowhere

    def finish(self, touched):
        """Whether the slots can be filled by touching these contests and, within the limits, any others."""
        if any(dead & touched == dead for dead in self.dead):
            return False
        now, items = [], Counter()  # the slots that each kind fits without touching anything else
        for kind, count in self.kinds:
            fits = 0
            for cost, slots in kind:
                if not cost & ~touched:
                    fits |= slots & self.slots
            now.append(fits)
            if fits:
                items[fits] += count
        items, holder = capped(items), {}
        empty = [slot for slot in bits(self.slots) if not place(items, holder, slot, set())]
        if not empty:
            return True
        gains = self.gains(touched, items, holder, empty)
        if any(self.best(gains, touched, *limit) < len(empty) for limit in self.limits):
            return False
        failed = []
        for more in sorted(min((self.ways_out(slot, touched, now, items, holder) for slot in empty), key=len),
                           key=lambda more: (-sum(gains[c] for c in bits(more)), more)):
            if more in self.replaceable and any(self.no_better(more, other) for other in failed):
                continue
            if self.finish(touched | more):
                return True
            self.dead.append(touched | more)
            failed.append(more)
        return False

    def gains(self, touched, items, holder, empty):
        """{contest that can still be touched: how many of the empty slots it would fill}, at most."""
        gains, known = {}, {}
        for contest, offer in self.offers.items():
            if contest & touched or not self.allowed(touched | contest):
                continue
            offered = frozenset(offer.items())
            if offered not in known:
                more, moved = items + capped(offer), dict(holder)
                known[offered] = sum(place(more, moved, slot, set()) for slot in empty)
            gains[contest] = known[offered]
        return gains

    @staticmethod
    def best(gains, touched, contests, most):
        """How many slots the contests still allowed by one limit can fill, at most."""
        limited = sorted((gain for c, gain in gains.items() if c & contests), reverse=True)
        return (sum(limited[:most - (touched & contests).bit_count()])
                + sum(gain for c, gain in gains.items() if not c & contests))

    def ways_out(self, slot, touched, now, items, holder):
        """The sets of contests one of which has to be touched to fill `slot`. Too few items reach it and the slots that could make
        room for it, so one of these needs a task that it can't have yet."""
        visited = set()
        place(items, holder, slot, visited)
        stuck = slot | sum(holder[i] for i in visited)
        return {cost & ~touched for (kind, _), fits in zip(self.kinds, now) for cost, slots in kind
                if cost & ~touched and slots & stuck & ~fits and self.allowed(touched | cost)}

    def no_better(self, contest, failed):
        """Any solution with `contest` would still be one with `failed` in its place."""
        return (failed in self.own and self.own[contest] <= self.own[failed]
                and all(contest & contests or not failed & contests for contests, _ in self.limits))
