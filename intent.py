"""Small offline multinomial naive Bayes intent classifier with Laplace smoothing."""

import math
import re
from collections import Counter

EXAMPLES = {
    "track_order": (
        "where is my order where is my food find my rider show location "
        "track delivery what is the status when will it arrive eta arrival time "
        "has it been picked up current position how far away"
    ),
    "explain_delay": (
        "why is my order late why is my delivery delayed reason for delay "
        "what is taking so long late overdue rider stuck slow waiting forever "
        "food still not here held up running behind why hasn't it arrived"
    ),
}


def words(text):
    return re.findall("[a-z]+", text.lower())


counts = {label: Counter(words(text)) for label, text in EXAMPLES.items()}
vocabulary = set().union(*counts.values())


def predict(question):
    tokens = [w for w in words(question) if w in vocabulary]

    def score(label):
        freq = counts[label]
        total = freq.total() + len(vocabulary)
        return sum(math.log((freq[t] + 1) / total) for t in tokens)

    return max(counts, key=score)
