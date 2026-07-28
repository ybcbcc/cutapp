
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from ..services.segmenter import process_folder

router = APIRouter(prefix="/vedio_segmentation", tags=["Video Segmentation"])

class SegmentationRequest(BaseModel):
    folder_path: str

@router.post("/start")
def start_segmentation(request: SegmentationRequest):
    # Running in thread pool because it's blocking and CPU intensive
    # But for simplicity, we can run it synchronously or use run_in_executor
    # FastAPI runs sync functions in thread pool automatically.
    
    # Since process_folder is synchronous and heavy, we should define it as def (not async def)
    # or wrap it. The code below calls process_folder directly.
    # FastAPI will run this in a threadpool if I define it as `def`.
    # Wait, if I define `async def`, I block the loop.
    # So I should use `def start_segmentation`.
    
    # But for better responsiveness, maybe use BackgroundTasks?
    # User just wants the result? It might take a long time.
    # The request implies "help me add a feature... traverse... put into output".
    # A long running request is okay for a local tool.
    
    result = process_folder(request.folder_path)
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return result
