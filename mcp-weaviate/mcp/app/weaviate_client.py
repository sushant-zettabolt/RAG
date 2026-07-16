import os, time, weaviate
from weaviate.classes.init import Auth
from weaviate.classes.config import Configure, Property, DataType

COLLECTION = "DocumentChunk"

def get_client():
    return weaviate.connect_to_custom(
        http_host=os.environ["WEAVIATE_HOST"],
        http_port=int(os.getenv("WEAVIATE_HTTP_PORT", "8080")), http_secure=False,
        grpc_host=os.environ["WEAVIATE_HOST"],
        grpc_port=int(os.getenv("WEAVIATE_GRPC_PORT", "50051")), grpc_secure=False,
        auth_credentials=Auth.api_key(os.environ["WEAVIATE_API_KEY"]),
    )

def connect_with_retry(attempts=30, delay=2):
    last = None
    for _ in range(attempts):
        c = None
        try:
            c = get_client()
            if c.is_ready():
                return c
            # Connected but not ready yet: close before retrying, or each of the
            # remaining attempts strands another live connection.
            c.close()
        except Exception as e:
            last = e
            if c:
                try:
                    c.close()
                except Exception:
                    pass
        time.sleep(delay)
    raise RuntimeError(f"Weaviate not reachable: {last}")

def ensure_schema(client):
    if client.collections.exists(COLLECTION):
        return
    client.collections.create(
        name=COLLECTION,
        vectorizer_config=Configure.Vectorizer.none(),   # client-supplied vectors
        properties=[
            Property(name="content", data_type=DataType.TEXT),
            Property(name="department", data_type=DataType.TEXT),
            Property(name="securityGroups", data_type=DataType.TEXT_ARRAY),
            Property(name="projects", data_type=DataType.TEXT_ARRAY),
            Property(name="sensitivityLabel", data_type=DataType.TEXT),
            Property(name="isPublic", data_type=DataType.BOOL),
        ],
    )
