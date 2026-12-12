from datetime import datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class RoadmapEdgeSchema(BaseModel):
    id: str
    source: str
    target: str


class RoadmapNodeInputSchema(BaseModel):
    id: str = Field(..., min_length=1, max_length=80)
    title: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    x: float = 0.0
    y: float = 0.0
    order_index: int = 0
    question_ids: List[int] = Field(default_factory=list)


class RoadmapQuestionSummaryOut(BaseModel):
    id: int
    question_type: str
    title: str
    topic: str
    difficulty: str
    recommended_minutes: int
    marks: float
    database_key: str = ""
    database_name: str = ""
    status: str = "unanswered"
    best_passed_count: int = 0
    total_count: int = 0
    is_practice: bool = True


class RoadmapNodeOut(BaseModel):
    id: str
    title: str
    description: str = ""
    x: float = 0.0
    y: float = 0.0
    order_index: int = 0
    question_ids: List[int] = Field(default_factory=list)
    questions: List[RoadmapQuestionSummaryOut] = Field(default_factory=list)
    solved_count: int = 0
    total_count: int = 0


class RoadmapUpdateRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    description: str = ""
    is_published: bool = True
    nodes: List[RoadmapNodeInputSchema] = Field(default_factory=list)
    edges: List[RoadmapEdgeSchema] = Field(default_factory=list)


class RoadmapOut(BaseModel):
    id: int
    track: Literal["coding", "sql"]
    title: str
    description: str = ""
    is_published: bool = True
    nodes: List[RoadmapNodeOut] = Field(default_factory=list)
    edges: List[RoadmapEdgeSchema] = Field(default_factory=list)
    total_topics: int = 0
    total_questions: int = 0
    total_solved: int = 0
    updated_at: Optional[datetime] = None
