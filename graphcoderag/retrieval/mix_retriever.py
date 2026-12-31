"""
Mix Retriever -- finds code by three clues: meaning, the same words, and past changes.

Each clue ranks the pieces of code (whole functions, classes and module code). A piece gets
1 / (60 + rank) from each. The first half of the results are the best pieces, the others each
come from a file that is not shown yet, because one change often needs several files.

Usage:
    from graphcoderag.retrieval.mix_retriever import MixRetriever
    with MixRetriever(collection_name) as search:
        results, sure = search.retrieve("How does route matching work?")
"""
from typing import Dict, List, NamedTuple, Optional

from graphcoderag.retrieval.vector_retriever import RetrievalResult
from graphcoderag.storage.clue_store import CluesNotLoaded, ClueStore
from graphcoderag.storage.faiss_store import FaissVectorStore

K = 60               # how slowly points fall with the rank
AGREE_ON = 3         # best files of each clue
FEWEST_FILES = 10    # in a smaller project, clues agree by chance
LABELS = {
    True: "The first result is probably in the right file: all clues agree on it.",
    False: "Not sure about the first result: the clues do not agree. Check the others too.",
}


class Answer(NamedTuple):
    results: List[RetrievalResult]
    sure: Optional[bool]  # about the file of the first result only. None in a small project


def _best_first(points: Dict[str, float], place) -> List[str]:
    """Everything with points. *place* decides between equal ones, so that an answer never changes by itself."""
    return sorted((key for key in points if points[key] > 0), key=lambda key: (-points[key], place(key)))


class MixRetriever:
    """Search in one loaded repository."""

    def __init__(self, collection_name: str):
        """Raises CluesNotLoaded when the repository has no word index, or one from another load."""
        self.store = FaissVectorStore(collection_name=collection_name)
        self.clues = ClueStore(self.store.index_dir)
        # Another program may have loaded the repository just now
        # shortcut: a change that moves no line is not noticed, until two loads at once are common
        pieces = {i for i, meta in self.store.metadata.items() if not meta["is_child"]}
        if pieces and pieces != self.clues.pieces:
            self.close()
            raise CluesNotLoaded()

    def _meaning(self, question: str) -> Dict[str, float]:
        """The best similarity of each piece. A large one has vectors only for its parts."""
        points = {}
        for found in self.store.search(question, top_k=self.store.count()):  # best first
            points.setdefault(found["metadata"].get("parent_id") or found["chunk_id"], 1 - found["distance"])
        return points

    def retrieve(self, question: str, top_k: int = 10, use_past: bool = True) -> Answer:
        """The best pieces of code, and whether the first one can be trusted."""
        pieces = {i: meta for i, meta in self.store.metadata.items() if not meta["is_child"]}
        if not pieces:
            return Answer([], None)
        file = {i: meta["file_path"].replace("\\", "/") for i, meta in pieces.items()}

        def place(i):
            return file[i], pieces[i]["start_line"], i

        ranks, best_files = [], []  # per clue
        for points in (self._meaning(question), self.clues.code(question)):
            order = _best_first(points, place)
            ranks.append({i: rank for rank, i in enumerate(order, 1)})
            of_files = {}
            for i in order:
                of_files.setdefault(file[i], points[i])
            best_files.append(_best_first(of_files, str)[:AGREE_ON])
        if use_past and self.clues.has_past:
            order = _best_first(self.clues.past(question), str)
            of_files = {path: rank for rank, path in enumerate(order, 1)}
            ranks.append({i: of_files[file[i]] for i in pieces if file[i] in of_files})
            best_files.append(order[:AGREE_ON])

        score = {i: sum(1 / (K + rank[i]) for rank in ranks if i in rank) for i in pieces}
        order = sorted(pieces, key=lambda i: (-score[i], place(i)))
        chosen, rest = order[:(top_k + 1) // 2], order[(top_k + 1) // 2:]
        shown, again = {file[i] for i in chosen}, []
        for i in rest:
            (again if file[i] in shown else chosen).append(i)
            shown.add(file[i])
        chosen = (chosen + again)[:top_k]

        sure = None
        if len(set(file.values())) >= FEWEST_FILES:
            sure = all(file[chosen[0]] in best for best in best_files)
        return Answer([self._result(i, score[i]) for i in chosen], sure)

    def _result(self, chunk_id: str, score: float) -> RetrievalResult:
        meta = self.store.metadata[chunk_id]
        return RetrievalResult(
            chunk_id=chunk_id, name=meta["name"], file_path=meta["file_path"], chunk_type=meta["chunk_type"],
            start_line=meta["start_line"], end_line=meta["end_line"], source_code=meta["source_code"],
            docstring=meta["docstring"], score=score, source="mix", parent_class=meta["parent_class"])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        self.clues.close()
