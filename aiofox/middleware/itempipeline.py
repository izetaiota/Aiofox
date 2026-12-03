from aiofox.middleware.manager import MiddlewareManager
from aiofox.utils.common import build_component_list


class ItemPipelineManager(MiddlewareManager):
    component_name = 'item pipeline'

    @classmethod
    def _get_mwlist_from_settings(cls, settings):
        return build_component_list(settings.getwithbase('ITEM_PIPELINES'))

    def _add_middleware(self, pipe):
        super()._add_middleware(pipe)
        if hasattr(pipe, 'process_item'):
            self.methods['process_item'].append(pipe.process_item)

    async def process_item(self, item, spider):
        validate = getattr(item, 'validate', None)
        if callable(validate):
            # raises ItemValidationError, which the scraper reports as an item error
            validate()
        return await self._process_chain('process_item', item, spider)
