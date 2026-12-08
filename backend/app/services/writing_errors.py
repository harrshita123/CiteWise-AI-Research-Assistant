class WritingProviderError(Exception):
    def __init__(self, category):
        self.category = category
        super().__init__(category)
