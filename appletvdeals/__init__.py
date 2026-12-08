from redbot.core.bot import Red

from .appletvdeals import AppleTVDeals

__red_end_user_data_statement__ = (
    "This cog stores the Discord user ID of users who create price watches, along with their "
    "watched Apple TV item IDs, target prices, store country and alert preferences. "
    "No message content is stored."
)


async def setup(bot: Red) -> None:
    await bot.add_cog(AppleTVDeals(bot))
