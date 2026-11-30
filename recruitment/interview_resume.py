"""
recruitment/interview_resume.py

The candidate's resume, ready to go on an interview's calendar invite (the Teams / Outlook invitation that
shares the meeting link), so interviewers get it in the same mail as the link.

A missing file, a file over the size cap or any read problem simply means no attachment: the invite is never
held up by it. (Files over 3 MB reach Outlook through an upload session; see outlook_auth.methods.)
"""

import logging
import mimetypes
import os

logger = logging.getLogger(__name__)

# a resume bigger than this is not put on the invite (Microsoft allows 150 MB; a resume never needs it)
MAX_INVITE_ATTACHMENT_BYTES = 10 * 1024 * 1024


def resume_for_invite(candidate):
    """``[{"name", "content", "content_type"}]`` with the candidate's resume, or ``[]`` when it cannot go on the invite."""
    resume = getattr(candidate, "resume", None)
    if not resume or not getattr(resume, "name", ""):
        return []
    name = os.path.basename(resume.name)
    try:
        if resume.size > MAX_INVITE_ATTACHMENT_BYTES:
            logger.warning("Resume of candidate %s is too large to put on the invite", getattr(candidate, "pk", None))
            return []
        resume.open("rb")
        try:
            content = resume.read()
        finally:
            resume.close()
    except (OSError, ValueError) as error:  # missing from storage, or unreadable
        logger.warning("Resume of candidate %s could not be put on the invite: %s", getattr(candidate, "pk", None), error)
        return []
    return [{"name": name, "content": content, "content_type": mimetypes.guess_type(name)[0] or "application/octet-stream"}]
