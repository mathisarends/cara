from pydantic import AliasChoices, BaseModel, Field


class SearchHit(BaseModel):
    url: str = Field(min_length=1)
    title: str = ""
    snippet: str = ""


class VendorHit(SearchHit):
    snippet: str = Field(
        default="", validation_alias=AliasChoices("snippet", "description")
    )
    excerpts: list[str] = Field(default_factory=list)


class SearchResponse(BaseModel):
    results: list[VendorHit]


class ProviderError(RuntimeError):
    """The provider could not serve a search or returned an invalid response."""


def normalize_hits(rows: list[VendorHit], limit: int) -> list[SearchHit]:
    return [
        SearchHit(
            url=row.url,
            title=row.title,
            snippet=(row.snippet or " ".join(row.excerpts))[:1000],
        )
        for row in rows[:limit]
    ]
