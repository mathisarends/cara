from typing import Annotated

from pydantic import BaseModel, Field

type Latitude = Annotated[float, Field(ge=-90, le=90)]
type Longitude = Annotated[float, Field(ge=-180, le=180)]


class Coordinates(BaseModel):
    latitude: Latitude
    longitude: Longitude
