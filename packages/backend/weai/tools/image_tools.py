from __future__ import annotations

import logging
from typing import Optional

from fastapi import Request

from weai.models.chats.repository import Chats
from weai.models.users import UserModel
from weai.routers.images import CreateImageForm, EditImageForm, image_edits, image_generations
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.document_image_consent import has_approved_document_image_choice, is_office_document_context
from weai.utils.json_codec import JSONCodec
from weai.utils.terminals import upload_files_to_terminal

log = logging.getLogger(__name__)


async def _document_image_generation_allowed(
    metadata: dict | None,
    chat_id: str | None,
    message_id: str | None,
    user_data: dict | None,
) -> bool:
    if not is_office_document_context(metadata) or not is_saved_chat_id(chat_id) or not message_id or not user_data:
        return False
    try:
        user = UserModel(**user_data)
    except Exception:
        return False

    chat = await Chats.get_accessible_chat_by_id(chat_id, user, permission='write')
    if not chat:
        return False
    message = await Chats.get_message_by_id_and_message_id(chat_id, message_id)
    if not message or (message.get('user_id') or chat.user_id) != user.id:
        return False
    return has_approved_document_image_choice(message.get('output'))


async def generate_image(
    prompt: str,
    size: Optional[str] = None,
    __request__: Request = None,
    __user__: dict = None,
    __event_emitter__: callable = None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __metadata__: dict = None,
    __event_call__: callable = None,
) -> str:
    """
    Generate an image for an Office document after the user explicitly chose it.

    Before calling this tool, call ask_user by itself with the id
    `document_image_generation`. Its first option must be labelled `Generate image` and
    its second option must decline generation. Call this tool only after the user chose
    `Generate image` for the current Office-document turn.

    :param prompt: A detailed description of the image to generate
    :param size: Optional output size in WIDTHxHEIGHT pixels (e.g. "1536x1024"), supported by the configured image model.
        Omit to use the configured default.
    :return: Image URLs and, when a terminal is selected, terminal_path for display_file or further processing.
    """
    if __request__ is None:
        return JSONCodec.dumps({'error': 'Request context not available'})
    if not await _document_image_generation_allowed(__metadata__, __chat_id__, __message_id__, __user__):
        return JSONCodec.dumps({'error': 'Document image generation requires a saved user choice.'})

    try:
        user = UserModel(**__user__) if __user__ else None

        images = await image_generations(
            request=__request__,
            form_data=CreateImageForm(prompt=prompt, size=size),
            metadata=(
                {'channel_id': __chat_id__.removeprefix('channel:'), 'message_id': __message_id__}
                if isinstance(__chat_id__, str) and __chat_id__.startswith('channel:')
                else None
            ),
            user=user,
        )

        await upload_files_to_terminal(
            __request__, user, images, __metadata__ or {}, {'__event_call__': __event_call__}
        )

        # Prepare file entries for the images
        image_files = [{'type': 'image', **img} for img in images]

        # Persist files to DB if chat context is available
        if is_saved_chat_id(__chat_id__) and __message_id__ and images:
            db_files = await Chats.add_message_files_by_id_and_message_id(
                __chat_id__,
                __message_id__,
                image_files,
            )
            if db_files is not None:
                image_files = db_files

        # Emit the images to the UI if event emitter is available
        if __event_emitter__ and image_files:
            await __event_emitter__(
                {
                    'type': 'chat:message:files',
                    'data': {
                        'files': image_files,
                    },
                }
            )
            # Return a message indicating the image is already displayed
            return JSONCodec.dumps(
                {
                    'status': 'success',
                    'message': (
                        'The image is already visible in chat. Use terminal_path with terminal tools or '
                        'display_file when available to continue the requested task.'
                    ),
                    'images': images,
                },
                ensure_ascii=False,
            )

        return JSONCodec.dumps({'status': 'success', 'images': images}, ensure_ascii=False)
    except Exception as e:
        log.exception(f'generate_image error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def edit_image(
    prompt: str,
    image_urls: list[str],
    size: Optional[str] = None,
    __request__: Request = None,
    __user__: dict = None,
    __event_emitter__: callable = None,
    __chat_id__: str = None,
    __message_id__: str = None,
    __metadata__: dict = None,
    __event_call__: callable = None,
) -> str:
    """
    Transform one or more existing images according to a text prompt.
    Supports targeted edits such as adding, removing, replacing, inpainting, extending, or compositing image content.

    :param prompt: A description of the transformation to apply to the provided images
    :param image_urls: Source image URLs to modify or use as composition inputs
    :param size: Optional output size in WIDTHxHEIGHT pixels (e.g. "1536x1024"), supported by the configured image model.
        Omit to use the configured default.
    :return: Image URLs and, when a terminal is selected, terminal_path for display_file or further processing.
    """
    if __request__ is None:
        return JSONCodec.dumps({'error': 'Request context not available'})

    try:
        user = UserModel(**__user__) if __user__ else None

        images = await image_edits(
            request=__request__,
            form_data=EditImageForm(prompt=prompt, image=image_urls, size=size),
            metadata=(
                {'channel_id': __chat_id__.removeprefix('channel:'), 'message_id': __message_id__}
                if isinstance(__chat_id__, str) and __chat_id__.startswith('channel:')
                else None
            ),
            user=user,
        )

        await upload_files_to_terminal(
            __request__, user, images, __metadata__ or {}, {'__event_call__': __event_call__}
        )

        # Prepare file entries for the images
        image_files = [{'type': 'image', **img} for img in images]

        # Persist files to DB if chat context is available
        if is_saved_chat_id(__chat_id__) and __message_id__ and images:
            db_files = await Chats.add_message_files_by_id_and_message_id(
                __chat_id__,
                __message_id__,
                image_files,
            )
            if db_files is not None:
                image_files = db_files

        # Emit the images to the UI if event emitter is available
        if __event_emitter__ and image_files:
            await __event_emitter__(
                {
                    'type': 'chat:message:files',
                    'data': {
                        'files': image_files,
                    },
                }
            )
            # Return a message indicating the image is already displayed
            return JSONCodec.dumps(
                {
                    'status': 'success',
                    'message': (
                        'The edited image is already visible in chat. Use terminal_path with terminal tools or '
                        'display_file when available to continue the requested task.'
                    ),
                    'images': images,
                },
                ensure_ascii=False,
            )

        return JSONCodec.dumps({'status': 'success', 'images': images}, ensure_ascii=False)
    except Exception as e:
        log.exception(f'edit_image error: {e}')
        return JSONCodec.dumps({'error': str(e)})
