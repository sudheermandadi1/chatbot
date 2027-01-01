from openai import AsyncOpenAI

client = AsyncOpenAI()


async def generate_embeddings(
    texts: list[str],
) -> list[list[float]]:

    if not texts:
        return []

    response = await client.embeddings.create(
        model="text-embedding-3-small",
        input=texts,
    )

    return [
        item.embedding
        for item in response.data
    ]