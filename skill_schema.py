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


class Qualification(BaseModel):
    name: str = Field(description="Degree, diploma, licence or certification, e.g. 'B.Com', 'GNM nursing', 'CA'")
    required: bool = Field(description="true when the posting says it is required, false when preferred")
    evidence: str = Field(description="Sentence copied exactly from the posting")


class JobProfile(BaseModel):
    """What kind of job this is. Used to compare a whole resume with the job."""

    function: Optional[str] = Field(default=None, description="Job function, e.g. 'Accounting', 'Sales', 'Nursing', 'Software engineering', 'Teaching', 'Civil engineering'")
    domain: Optional[str] = Field(default=None, description="Industry of the employer or work, e.g. 'Banking', 'Hospital', 'SaaS', 'Construction', 'Retail'")
    seniority: Literal["entry", "junior", "mid", "senior", "lead", "manager", "executive", "unspecified"] = "unspecified"
    shift: Literal["day", "night", "rotational", "flexible", "unspecified"] = "unspecified"
    qualifications: list[Qualification] = Field(default_factory=list)


class JobExtraction(SkillExtraction):
    """Full extraction: skills, every fact, and the job profile (Gemini-only mode)."""

    profile: Optional[JobProfile] = None


class BatchItem(JobExtraction):
    job: int = Field(description="The number of the JOB block this answer is for")


class BatchExtraction(BaseModel):
    """Answer for several jobs sent in one request (one entry per job)."""

    jobs: list[BatchItem]
