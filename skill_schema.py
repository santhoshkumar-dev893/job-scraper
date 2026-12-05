from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class RequirementLevel(str, Enum):
    MANDATORY = "mandatory"
    PREFERRED = "preferred"
    OPTIONAL = "optional"
    UNSPECIFIED = "unspecified"


class ExtractedSkill(BaseModel):
    name: str
    level: RequirementLevel
    evidence: str
    confidence: float = Field(ge=0.0, le=1.0)


class ExtractedFacts(BaseModel):
    """Job facts used for scoring. Every field is null unless the posting states it."""

    ctc_min_lpa: Optional[float] = Field(default=None, description="Minimum CTC in Indian rupees lakhs per annum")
    ctc_max_lpa: Optional[float] = Field(default=None, description="Maximum CTC in Indian rupees lakhs per annum")
    exp_min_years: Optional[float] = Field(default=None, description="Minimum years of overall experience required")
    exp_max_years: Optional[float] = Field(default=None, description="Maximum years of overall experience")
    notice_period_days: Optional[int] = Field(default=None, description="Longest notice period accepted, in days; 0 for immediate joiners")
    work_mode: Optional[Literal["remote", "hybrid", "onsite"]] = None
    evidence: list[str] = Field(default_factory=list, description="Sentences copied exactly from the posting that state these facts")


class SkillExtraction(BaseModel):
    skills: list[ExtractedSkill]
    facts: Optional[ExtractedFacts] = None
