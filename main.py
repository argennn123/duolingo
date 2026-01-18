from fastapi import FastAPI
import uvicorn
from mysite.admin.setup import setup_admin
from mysite.routers import ws_chat, chat
from mysite.api import (users, follow, language, superFollow, chat_member, message, add_friends,
                                 country, lesson_level, achievement, course, lesson, maxFollow,
                                 auth, chat, lesson_complete)

duolingo_app = FastAPI(title='Duolingo')

setup_admin(duolingo_app)
duolingo_app.include_router(chat.chat_router, prefix="/chat")
duolingo_app.include_router(users.user_router)
duolingo_app.include_router(follow.follow_router)
duolingo_app.include_router(superFollow.super_follow_router)
duolingo_app.include_router(message.message_router)
duolingo_app.include_router(add_friends.add_friends_router)
duolingo_app.include_router(country.country_router)
duolingo_app.include_router(lesson_level.lesson_level_router)
duolingo_app.include_router(achievement.achievement_router)
duolingo_app.include_router(language.language_router)
duolingo_app.include_router(course.course_router)
duolingo_app.include_router(lesson.lesson_router)
duolingo_app.include_router(chat_member.chat_member_router)
duolingo_app.include_router(maxFollow.max_follow_router)
duolingo_app.include_router(auth.auth_router)
duolingo_app.include_router(lesson_complete.lesson_completion_router)


from fastapi.middleware.cors import CORSMiddleware

duolingo_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # на проде лучше конкретные домены
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if __name__ == '__main__':
    uvicorn.run(duolingo_app, host='127.0.0.1', port=8001)
