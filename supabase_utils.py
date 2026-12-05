from supabase import create_client, Client
import config # Import configuration
from typing import Optional, Any, Dict
from models import Resume, MatchResult
import datetime # Import datetime module
import logging # Import logging

# --- Initialize Supabase Client ---
# Ensure URL and Key are provided
if not config.SUPABASE_URL or not config.SUPABASE_SERVICE_ROLE_KEY:
    raise ValueError("Supabase URL and Key must be set in environment variables or config.")

supabase: Client = create_client(config.SUPABASE_URL, config.SUPABASE_SERVICE_ROLE_KEY)

# --- Supabase Functions ---
# Job ingest (fetching and saving jobs) lives in the ingest/ package.

def get_jobs_to_score(limit: int) -> list:
    """
    Fetches jobs from the Supabase 'jobs' table that need scoring.
    Filters by is_active = true and resume_score = null.
    Selects only necessary fields (job_id, job_title, description).
    Orders by scraped_at ascending to process older jobs first.
    """
    if limit <= 0:
        logging.warning("Limit for jobs to score must be positive.")
        return []

    try:
        logging.info(f"Fetching up to {limit} jobs needing scoring...")
        # Select fields needed for scoring
        response = supabase.table(config.SUPABASE_TABLE_NAME)\
                           .select("job_id, job_title, company, description, level")\
                           .eq("is_active", True)\
                           .is_("resume_score", None)\
                           .order("scraped_at", desc=False)\
                           .limit(limit)\
                           .execute()

        if response.data:
            logging.info(f"Successfully fetched {len(response.data)} jobs to score.")
            return response.data
        else:
            logging.info("No jobs found needing scoring at this time.")
            return []

    except Exception as e:
        logging.error(f"Error fetching jobs to score from Supabase: {e}")
        return []

def get_top_scored_jobs_to_apply(limit: int) -> list:
    """
    Fetches the top-scored jobs from Supabase that are ready for application.
    Filters by is_active = true, resume_score is not null, and status is null.
    Orders by resume_score descending.
    Selects fields needed for the application process.
    """
    if limit <= 0:
        logging.warning("Limit for jobs to apply must be positive.")
        return []

    try:
        logging.info(f"Fetching up to {limit} top-scored jobs to apply for...")
        response = supabase.table(config.SUPABASE_TABLE_NAME)\
                           .select("job_id, job_title, company, resume_score")\
                           .eq("is_active", True)\
                           .eq("status", "new")\
                           .not_.is_("resume_score", None)\
                           .order("resume_score", desc=True)\
                           .limit(limit)\
                           .execute()

        if response.data:
            logging.info(f"Successfully fetched {len(response.data)} top-scored jobs to apply for.")
            return response.data
        else:
            logging.info("No top-scored jobs found ready for application at this time.")
            return []

    except Exception as e:
        logging.error(f"Error fetching top-scored jobs to apply for from Supabase: {e}")
        return []

def get_top_scored_jobs_for_resume_generation(limit: int) -> list:
    """
    Fetches the top-scored jobs from Supabase using the RPC 'get_top_scored_jobs_custom_sort'.
    p_page_number is set to 1 and p_page_size is set to the limit.
    Selects fields needed for the application process.
    """
    if limit <= 0:
        logging.warning("Limit for jobs to apply must be positive.")
        return []

    try:
        logging.info(f"Fetching up to {limit} top-scored jobs to apply for using RPC 'get_top_scored_jobs_custom_sort'...")
        response = supabase.rpc(
                "get_jobs_for_resume_generation_custom_sort",
                {"p_page_number": 1, "p_page_size": limit}
            ).execute()

        if response.data:
            logging.info(f"Successfully fetched {len(response.data)} top-scored jobs to apply for via RPC.")
            return response.data
        else:
            # Check for RPC specific errors if any, or just log general empty data
            if hasattr(response, 'error') and response.error:
                logging.error(f"Error calling RPC 'get_top_scored_jobs_custom_sort': {response.error.message}")
            else:
                logging.info("No top-scored jobs found ready for application at this time via RPC.")
            return []

    except Exception as e:
        logging.error(f"Error fetching top-scored jobs to apply for from Supabase RPC: {e}")
        return []

def get_jobs_to_rescore(limit: int) -> list:
    """
    Fetches jobs from Supabase that are ready for re-scoring with a custom resume.
    Filters by is_active = true, resume_link is not null, and resume_score_stage = 'initial'.
    Orders by resume_score descending.
    Selects fields needed for the re-scoring process.
    """
    if limit <= 0:
        logging.warning("Limit for jobs to rescore must be positive.")
        return []

    try:
        logging.info(f"Fetching up to {limit} jobs for re-scoring via RPC...")
        # Note: We updated the RPC to also return customized_resume_id
        response = supabase.rpc(
            "get_jobs_for_rescore", 
            {"p_limit_val": limit}   
        ).execute()

        if hasattr(response, 'data') and response.data is not None:
            if response.data: # Check if list is not empty
                logging.info(f"Successfully fetched {len(response.data)} jobs for re-scoring via RPC.")
                return response.data
            else:
                logging.info("No jobs found meeting re-scoring criteria via RPC at this time (empty list returned).")
                return []
        elif hasattr(response, 'error') and response.error: # Handle explicit error attribute
             logging.error(f"Error calling RPC get_jobs_for_rescore: {response.error}")
             return []
        else: # Fallback for unexpected response structure
            logging.warning(f"Unexpected response structure from RPC call: {response}")
            return []


    except Exception as e:
        logging.error(f"Exception calling RPC get_jobs_for_rescore: {e}", exc_info=True)
        return []

def update_job_score(job_id: str, score: int, resume_score_stage: str = "initial") -> bool:
    """
    Updates the 'resume_score' and 'resume_score_stage' for a specific job_id in the Supabase 'jobs' table.
    Returns True on success, False on failure.
    """
    if not job_id or score is None:
        logging.error(f"Invalid input for updating job score: job_id={job_id}, score={score}")
        return False

    if resume_score_stage not in ["initial", "custom"]:
        logging.error(f"Invalid resume_score_stage: {resume_score_stage}. Must be 'initial' or 'custom'.")
        return False

    try:
        logging.info(f"Updating score for job_id {job_id} to {score} and stage to {resume_score_stage}...")
        update_payload = {
            "resume_score": score,
            "resume_score_stage": resume_score_stage
        }
        response = supabase.table(config.SUPABASE_TABLE_NAME)\
                           .update(update_payload)\
                           .eq("job_id", job_id)\
                           .execute()

        # Check if the update was successful (response structure might vary)
        # A common pattern is checking if data is returned or count is non-zero
        if hasattr(response, 'data') and response.data:
             logging.info(f"Successfully updated score for job_id {job_id}.")
             return True
        elif hasattr(response, 'count') and response.count is not None and response.count > 0:
             logging.info(f"Successfully updated score for job_id {job_id} (count={response.count}).")
             return True
        elif not hasattr(response, 'data') and not hasattr(response, 'count'):
             # Handle cases where the response might not have data/count but didn't error
             logging.warning(f"Update score for job_id {job_id} executed, but response structure unclear: {response}")
             return True # Assume success if no exception occurred
        else:
             logging.warning(f"Update score for job_id {job_id} might have failed or job not found. Response: {response}")
             return False


    except Exception as e:
        logging.error(f"Error updating score for job_id {job_id} in Supabase: {e}")
        return False

def get_job_by_id(job_id: str) -> dict | None:
    """
    Fetches a single job record from the Supabase 'jobs' table based on job_id.
    """
    if not job_id:
        logging.error("No job_id provided to fetch job details.")
        return None
    if not hasattr(config, 'SUPABASE_TABLE_NAME') or not config.SUPABASE_TABLE_NAME:
        logging.error("SUPABASE_TABLE_NAME is not defined in config.py")
        return None

    try:
        logging.info(f"Fetching job details for job_id: {job_id} from table '{config.SUPABASE_TABLE_NAME}'")
        response = supabase.table(config.SUPABASE_TABLE_NAME)\
                           .select("company, job_title, level, description")\
                           .eq("job_id", job_id) \
                           .limit(1)\
                           .execute() # Assuming 'job_id' is the column name

        if response.data:
            logging.info(f"Successfully fetched job data for job_id: {job_id}.")
            return response.data[0] # Return the first matching job
        else:
            logging.warning(f"No job found for job_id: {job_id}")
            return None

    except Exception as e:
        logging.error(f"Error fetching job data from Supabase for job_id {job_id}: {e}")
        return None

def upload_customized_resume_to_storage(file_content: bytes, destination_path: str) -> Optional[str]:
    """
    Uploads the generated resume PDF (as bytes) to Supabase Storage.

    Args:
        file_content: The resume content in bytes.
        destination_path: The desired path and filename within the bucket
                          (e.g., "personalized_resumes/resume_job_12345.pdf").
                          Ensure this path is unique per job/resume.

    Returns:
        The destination path of the uploaded file, or None if upload fails.
    """
    if not file_content:
        logging.error("Cannot upload empty file content.")
        return None
    if not config.SUPABASE_STORAGE_BUCKET:
        logging.error("Supabase storage bucket name not configured.")
        return None

    try:
        logging.info(f"Uploading resume to Supabase Storage at path: {destination_path}")

        # Use upsert=True if you want to overwrite if a file with the same name exists,
        # otherwise False (or omit) to potentially get an error if it exists.
        # Ensure your destination_path includes job_id or similar for uniqueness.
        upload_response = supabase.storage.from_(config.SUPABASE_STORAGE_BUCKET)\
            .upload(
                path=destination_path,
                file=file_content,
                file_options={"content-type": "application/pdf", "upsert": "true"} # Set upsert based on desired behavior
            )

        logging.info(f"Successfully uploaded resume to path: {destination_path}")
        return destination_path

    except Exception as e:
        # Supabase client might raise specific exceptions, catch broadly for now
        logging.error(f"Error uploading file to Supabase Storage: {e}")
        # Attempt to remove partially uploaded file if possible/needed (more complex error handling)
        # try:
        #     supabase.storage.from_(config.SUPABASE_STORAGE_BUCKET).remove([destination_path])
        # except:
        #     logging.warning(f"Could not clean up potentially failed upload at {destination_path}")
        return None

def update_job_with_resume_link(job_id: str, customized_resume_id: str,  new_status: Optional[str] = "resume_generated") -> bool:
    """
    Updates the job record in the Supabase table with the resume link and optionally a new status.

    Args:
        job_id: The unique ID of the job to update.
        customized_resume_id: The id the generated resume in Supabase customized_resumes table.
        new_status: The status to set for the job after processing (e.g., 'resume_generated').
                    Set to None to only update the link without changing status.

    Returns:
        True if the update was successful, False otherwise.
    """
    if not job_id or not customized_resume_id:
        logging.error("Job ID and Customized Resume id are required for updating the job.")
        return False

    try:
        update_data = {"customized_resume_id": customized_resume_id}
        # if new_status:
        #     update_data["job_state"] = new_status # Assuming 'status' is your column name

        logging.info(f"Updating job {job_id} with resume link, resume id and status '{new_status or 'unchanged'}'...")

        response = supabase.table(config.SUPABASE_TABLE_NAME)\
                           .update(update_data)\
                           .eq("job_id", job_id)\
                           .execute()

        # Check if the update affected any rows (response.data might contain updated rows)
        if response.data:
            logging.info(f"Successfully updated job {job_id}.")
            return True
        else:
            # This might happen if the job_id didn't exist or matched 0 rows
            logging.warning(f"Update query executed for job {job_id}, but no rows seemed to be affected.")
            # Depending on strictness, you might return False here
            return False # Treat as failure if no row was confirmed updated

    except Exception as e:
        logging.error(f"Error updating job {job_id} in Supabase: {e}")
        return False

def save_customized_resume(resume_data: 'Resume', resume_path: str) -> Optional[Any]: # Return type changed
    """
    Saves a customized resume to the Supabase 'customized_resumes' table.

    Args:
        resume_data: A Resume object (Pydantic model) containing the resume details.
        resume_path: The path of the uploaded resume in storage.

    Returns:
        The ID (typically string UUID or integer) of the inserted resume if successful, None otherwise.
    """

    if not resume_path:
        logging.error("Resume Path is required for saving the resume.")
        return False

    if not resume_data:
        logging.error("No resume data provided to save.")
        return None

    if not hasattr(config, 'SUPABASE_CUSTOMIZED_RESUMES_TABLE_NAME') or \
       not config.SUPABASE_CUSTOMIZED_RESUMES_TABLE_NAME:
        logging.error("SUPABASE_CUSTOMIZED_RESUMES_TABLE_NAME is not defined in config.py")
        return None

    try:
        # Convert Pydantic model to dict for Supabase
        if hasattr(resume_data, 'model_dump'):
            data_to_insert = resume_data.model_dump(exclude_none=True)
        else:
            data_to_insert = resume_data.dict(exclude_none=True)

        data_to_insert['resume_link'] = resume_path

        logging.info(
            f"Saving customized resume for email: {getattr(resume_data, 'email', 'N/A')} "
            f"with path '{resume_path}' to table '{config.SUPABASE_CUSTOMIZED_RESUMES_TABLE_NAME}'"
        )

        response = supabase.table(config.SUPABASE_CUSTOMIZED_RESUMES_TABLE_NAME)\
                           .insert(data_to_insert)\
                           .execute()

        if response.data and len(response.data) > 0:
            inserted_record = response.data[0]
            if 'id' in inserted_record:
                resume_id = inserted_record['id']
                logging.info(
                    f"Successfully saved customized resume for {getattr(resume_data, 'email', 'N/A')} "
                    f"with ID: {resume_id}."
                )
                return resume_id
            else:
                logging.warning(
                    f"Customized resume for {getattr(resume_data, 'email', 'N/A')} saved, "
                    f"but 'id' key not found in the response data. Full record: {inserted_record}"
                )
                return None
        else:
            error_message = "Unknown error"
            if hasattr(response, 'error') and response.error:
                error_message = response.error
                logging.error(
                    f"Failed to save customized resume for {getattr(resume_data, 'email', 'N/A')}. "
                    f"Supabase Error: {error_message}"
                )
            elif hasattr(response, 'message') and response.message:
                error_message = response.message
                logging.error(
                    f"Failed to save customized resume for {getattr(resume_data, 'email', 'N/A')}. "
                    f"Supabase API Error: {error_message}"
                )
            else:
                logging.warning(
                    f"Customized resume for {getattr(resume_data, 'email', 'N/A')} might not have been saved "
                    f"or ID not returned. Response data is empty or missing. Response: {response}"
                )
            return None

    except Exception as e:
        logging.error(
            f"Error saving customized resume for {getattr(resume_data, 'email', 'N/A')} to Supabase: {e}",
            exc_info=True
        )
        return None

def get_customized_resume(resume_id: str) -> Optional[Dict[str, Any]]:
    """
    Fetches a customized resume record from Supabase by ID.
    """
    if not resume_id:
        return None
    
    try:
        logging.info(f"Fetching customized resume data from database for ID: {resume_id}")
        response = supabase.table(config.SUPABASE_CUSTOMIZED_RESUMES_TABLE_NAME)\
            .select("*")\
            .eq("id", resume_id)\
            .execute()
        
        if response.data and len(response.data) > 0:
            return response.data[0]
        return None
    except Exception as e:
        logging.error(f"Error fetching customized resume {resume_id}: {e}")
        return None


# --- Base Resume Functions ---
# These functions handle storing and retrieving the user's base resume
# securely via Supabase, instead of committing sensitive files to the repo.

def download_resume_from_storage(file_name: str = "resume.pdf") -> Optional[bytes]:
    """
    Downloads the user's resume PDF from the 'resumes' Supabase Storage bucket.

    Args:
        file_name: The name of the resume file in the storage bucket.

    Returns:
        The file content as bytes, or None if download fails.
    """
    bucket_name = config.SUPABASE_RESUME_STORAGE_BUCKET
    if not bucket_name:
        logging.error("Resume storage bucket name not configured (SUPABASE_RESUME_STORAGE_BUCKET).")
        return None

    try:
        logging.info(f"Downloading '{file_name}' from Supabase Storage bucket '{bucket_name}'...")
        file_bytes = supabase.storage.from_(bucket_name).download(file_name)

        if file_bytes:
            logging.info(f"Successfully downloaded '{file_name}' ({len(file_bytes)} bytes).")
            return file_bytes
        else:
            logging.warning(f"Downloaded empty content for '{file_name}' from bucket '{bucket_name}'.")
            return None

    except Exception as e:
        logging.error(f"Error downloading '{file_name}' from Supabase Storage: {e}")
        return None


def save_base_resume(resume_data: dict) -> bool:
    """
    Saves (upserts) the parsed base resume JSON to the 'base_resume' table.
    Deletes any existing rows first to ensure only one base resume exists.

    Args:
        resume_data: The parsed resume data as a dictionary.

    Returns:
        True if saved successfully, False otherwise.
    """
    if not resume_data:
        logging.error("No resume data provided to save.")
        return False

    table_name = config.SUPABASE_BASE_RESUME_TABLE_NAME
    try:
        # Delete any existing base resume rows (there should only be one)
        logging.info(f"Clearing existing base resume data from '{table_name}'...")
        supabase.table(table_name).delete().neq("id", "00000000-0000-0000-0000-000000000000").execute()

        # Insert the new base resume
        logging.info(f"Saving parsed base resume to '{table_name}'...")
        response = supabase.table(table_name).insert({
            "resume_data": resume_data
        }).execute()

        if response.data and len(response.data) > 0:
            logging.info(f"Successfully saved base resume to '{table_name}'.")
            return True
        else:
            logging.warning(f"Base resume insert returned no data. Response: {response}")
            return False

    except Exception as e:
        logging.error(f"Error saving base resume to Supabase: {e}", exc_info=True)
        return False


def get_base_resume() -> Optional[dict]:
    """
    Fetches the base resume JSON data from the 'base_resume' table.

    Returns:
        The resume data as a dictionary, or None if not found or on error.
    """
    table_name = config.SUPABASE_BASE_RESUME_TABLE_NAME
    try:
        logging.info(f"Fetching base resume from '{table_name}'...")
        response = supabase.table(table_name)\
            .select("resume_data")\
            .order("created_at", desc=True)\
            .limit(1)\
            .execute()

        if response.data and len(response.data) > 0:
            resume_data = response.data[0].get("resume_data")
            if resume_data:
                logging.info("Successfully fetched base resume data from Supabase.")
                return resume_data
            else:
                logging.warning("Base resume row found but 'resume_data' is empty.")
                return None
        else:
            logging.warning("No base resume found in Supabase. Please run the 'Parse Resume' workflow first.")
            return None

    except Exception as e:
        logging.error(f"Error fetching base resume from Supabase: {e}", exc_info=True)
        return None


DEFAULT_THEME_CONFIG = {
    "preset": "modern_tech",
    "typography": {
        "fontFamily": "Helvetica",
        "fontSizeScale": "normal",
        "lineSpacing": "normal",
    },
    "colors": {
        "primary": "#1976D2",
        "secondary": "#455A64",
        "text": "#212121",
        "light": "#757575",
        "divider": "#2C3E50",
    },
    "layout": {
        "headerAlignment": "left",
        "showDividers": True,
        "dividerThickness": 1,
        "skillsLayout": "grid_3col",
        "margins": "normal",
        "sectionOrder": [
            "summary",
            "skills",
            "experience",
            "education",
            "projects",
            "certifications",
            "languages",
        ],
        "hiddenSections": [],
        "customSectionTitles": {},
    },
}


def get_active_resume_style() -> dict:
    """
    Fetches the active resume style settings from the 'resume_style_settings' table.
    Falls back gracefully to DEFAULT_THEME_CONFIG if table or record does not exist.
    """
    table_name = getattr(config, "SUPABASE_RESUME_STYLE_TABLE_NAME", "resume_style_settings")
    try:
        response = supabase.table(table_name)\
            .select("*")\
            .eq("is_active", True)\
            .order("updated_at", desc=True)\
            .limit(1)\
            .execute()

        if response.data and len(response.data) > 0:
            theme_config = response.data[0].get("theme_config")
            if theme_config and isinstance(theme_config, dict):
                return theme_config
    except Exception as e:
        logging.warning(f"Could not fetch resume style from Supabase: {e}. Using default.")

    return DEFAULT_THEME_CONFIG



# =====================================================================
# JOB MATCHES TABLE FUNCTIONS (NEW - Improved Workflow)
# =====================================================================

def save_job_matches(supabase: Client, match_result: MatchResult, profile_id: str) -> bool:
    """
    Save a job match result to the job_matches table.
    
    Args:
        supabase: Supabase client
        match_result: MatchResult object from job_scorer
        profile_id: UUID of the profile
        
    Returns:
        True if successful, False otherwise
    """
    try:
        match_data = {
            "job_id": match_result.job_id,
            "profile_id": profile_id,
            "ats_score": match_result.ats_score,
            "gate_passed": match_result.gate_passed,
            "confidence_score": match_result.confidence_score,
            "heuristic_score": match_result.heuristic_score,
            "llm_score": match_result.llm_score,
            "matched_skills": match_result.matched_skills,
            "missing_skills": match_result.missing_skills,
            "mandatory_missing": match_result.mandatory_missing,
            "new_skills": match_result.new_skills,
            "path": match_result.path.value if hasattr(match_result.path, 'value') else str(match_result.path),
            "data_quality": match_result.data_quality.value if hasattr(match_result.data_quality, 'value') else str(match_result.data_quality),
            "warnings": match_result.warnings,
            "created_at": datetime.datetime.utcnow().isoformat(),
            "updated_at": datetime.datetime.utcnow().isoformat(),
        }
        
        response = supabase.table("job_matches").insert(match_data).execute()
        
        if response.data:
            logging.info(f"✅ Saved match: job_id={match_result.job_id}, gate_passed={match_result.gate_passed}")
            return True
        else:
            logging.error(f"❌ Failed to save match for job {match_result.job_id}")
            return False
            
    except Exception as e:
        logging.error(f"Error saving job match: {e}")
        return False


def record_pending_skills(
    supabase: Client,
    profile_id: str,
    job_id: str,
    skill_name: str,
    requirement: str,
    evidence: str
) -> bool:
    """
    Record a new skill discovered by LLM for human review.
    
    Note: New skills are stored in job_matches.new_skills (JSON), 
          not in a separate pending_skills table.
          Use vw_pending_skill_review view to query jobs with new skills.
    
    Args:
        supabase: Supabase client
        profile_id: UUID of the profile
        job_id: ID of the job
        skill_name: Name of the new skill
        requirement: Whether it's 'mandatory', 'nice_to_have', 'unspecified'
        evidence: Context where the skill was found
        
    Returns:
        True (new skills are already saved in job_matches.new_skills)
    """
    # New skills are already saved in job_matches.new_skills JSON column
    # No separate table needed - just log for reference
    logging.info(f"📝 New skill discovered: {skill_name} for job {job_id} (stored in job_matches.new_skills)")
    return True


def get_user_profiles(supabase: Client, is_active: bool = True) -> list:
    """Get user profiles from DB"""
    try:
        response = supabase.table("user_profiles").select("*").eq("is_active", is_active).execute()
        return response.data
    except Exception as e:
        logging.error(f"Error fetching profiles: {e}")
        return []


def get_active_jobs(supabase: Client, limit: int = 100) -> list:
    """Get active jobs from DB"""
    try:
        response = supabase.table("jobs").select("*").eq("is_active", True).limit(limit).execute()
        return response.data
    except Exception as e:
        logging.error(f"Error fetching jobs: {e}")
        return []
