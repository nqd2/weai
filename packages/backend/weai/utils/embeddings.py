import logging
import sys

from fastapi import HTTPException, Request
from weai.env import BYPASS_MODEL_ACCESS_CONTROL, GLOBAL_LOG_LEVEL
from weai.models.users import UserModel
from weai.providers.openai_connections import embeddings as openai_embeddings
from weai.utils.models import check_model_access

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)


async def generate_embeddings(
    request: Request,
    form_data: dict,
    user: UserModel,
    bypass_filter: bool = False,
):
    """
    Dispatch embeddings to an OpenAI-compatible provider.

    Args:
        request (Request): The FastAPI request context.
        form_data (dict): The input data sent to the endpoint.
        user (UserModel): The authenticated user.
        bypass_filter (bool): If True, disables access filtering (default False).

    Returns:
        dict: The embeddings response, following OpenAI API compatibility.
    """
    if BYPASS_MODEL_ACCESS_CONTROL:
        bypass_filter = True

    # Attach extra metadata from request.state if present
    if hasattr(request.state, 'metadata'):
        if 'metadata' not in form_data:
            form_data['metadata'] = request.state.metadata
        else:
            form_data['metadata'] = {
                **form_data['metadata'],
                **request.state.metadata,
            }

    # If "direct" flag present, use only that model
    if getattr(request.state, 'direct', False) and hasattr(request.state, 'model'):
        models = {
            request.state.model['id']: request.state.model,
        }
    else:
        models = request.app.state.MODELS

    model_id = form_data.get('model')
    if model_id not in models:
        raise Exception('Model not found')
    model = models[model_id]
    if model.get('owned_by') == 'ollama':
        raise HTTPException(status_code=400, detail='Ollama models are not supported.')

    # Access filtering
    if not getattr(request.state, 'direct', False):
        if not bypass_filter and user.role == 'user':
            await check_model_access(user, model)

    # Default: OpenAI or compatible backend
    return await openai_embeddings(
        request=request,
        form_data=form_data,
        user=user,
    )
