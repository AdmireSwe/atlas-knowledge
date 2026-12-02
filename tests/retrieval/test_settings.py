from typing import cast

import pytest

from atlas_knowledge.domain.retrieval import SearchSettings


@pytest.mark.parametrize("value", [True, 1.5])
def test_internal_settings_require_integer_ranks(value: object) -> None:
    with pytest.raises(ValueError, match="integers"):
        SearchSettings("hybrid", 1, 2, 2, cast(int, value))
