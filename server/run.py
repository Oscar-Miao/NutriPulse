from app.config import load_dotenv
from app.api.http import serve


if __name__ == "__main__":
    load_dotenv()
    serve()
