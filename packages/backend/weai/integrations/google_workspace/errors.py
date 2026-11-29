from fastapi import HTTPException


class GoogleWorkspaceConnectionError(HTTPException):
    def __init__(self, code: str, message: str, status_code: int):
        self.code = code
        self.message = message
        super().__init__(status_code=status_code, detail=message)
