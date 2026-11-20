from . import dating, discovery, fact_check, images, outline, plan, research, topic, write

STAGES = [
    ("topic", "Understanding the topic", topic.run),
    ("discovery", "Finding items", discovery.run),
    ("dating", "Verifying dates", dating.run),
    ("plan", "Planning the research", plan.run),
    ("research", "Researching and verifying facts", research.run),
    ("outline", "Outlining the blog", outline.run),
    ("write", "Writing the blog", write.run),
    ("fact_check", "Checking facts and overlap", fact_check.run),
    ("images", "Finding licensed images", images.run),
]