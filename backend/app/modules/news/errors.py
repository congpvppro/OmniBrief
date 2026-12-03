"""Domain-specific errors owned by the `news` module (`ARC-09`)."""

from __future__ import annotations

from fastapi import status

from app.core.errors import AppError


class ArticleNotFoundError(AppError):
    """Raised when a requested Article cannot be found."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Article not found"
    code = "ARTICLE_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/article-not-found"
