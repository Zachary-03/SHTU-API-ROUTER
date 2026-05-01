from openai import OpenAI
import os


client = OpenAI(
    base_url=os.getenv("OPENAI_BASE_URL", "https://your-public-domain.example.com/v1"),
    api_key=os.getenv("OPENAI_API_KEY", "YOUR_PROXY_API_KEY"),
)

response = client.completions.create(
    model=os.getenv("OPENAI_MODEL", "GPT-5.4"),
    prompt="Reply with exactly OK.",
    max_tokens=16,
)

print(response.choices[0].text)
