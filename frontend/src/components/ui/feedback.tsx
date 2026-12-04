import { parseAPIError } from "@/common/error";
import {
  Center,
  Spinner,
  Text,
  VStack,
  type CenterProps,
} from "@chakra-ui/react";
import type { ReactNode } from "react";
import { LoadingError } from "./error";

export function AppLoadingOverlay() {
  return (
    <Center h="100vh">
      <VStack>
        <Spinner size="lg" color="fg.muted" />
        <Text colorPalette="fg.muted">Loading...</Text>
      </VStack>
    </Center>
  );
}

export function ContentLoadingOverlay(
  props: CenterProps & React.RefAttributes<HTMLDivElement>,
) {
  const { ref, ...other } = props;

  return (
    <Center ref={ref} p="4" {...other}>
      <Spinner size="lg" color="fg.muted" />
    </Center>
  );
}

interface QueryViewProps<T> {
  query: {
    isLoading: boolean;
    isError: boolean;
    isSuccess: boolean;
    data: T | undefined;
    error: unknown;
  };
  children: (data: T) => ReactNode;
}

export function QueryView<T>({ query, children }: QueryViewProps<T>) {
  if (query.isError)
    return <LoadingError>{parseAPIError(query.error).message}</LoadingError>;
  if (query.isLoading) return <ContentLoadingOverlay />;
  if (query.isSuccess && query.data !== undefined) return children(query.data);
  return null;
}

type Query<T> = QueryViewProps<T>["query"];

interface MultiQueryViewProps<T extends readonly unknown[]> {
  queries: [...{ [K in keyof T]: Query<T[K]> }];
  children: (data: T) => ReactNode;
}

export function MultiQueryView<T extends readonly unknown[]>({
  queries,
  children,
}: MultiQueryViewProps<T>) {
  const list: readonly Query<unknown>[] = queries;

  const failed = list.find((query) => query.isError);
  if (failed)
    return <LoadingError>{parseAPIError(failed.error).message}</LoadingError>;

  if (list.some((query) => query.isLoading)) return <ContentLoadingOverlay />;

  if (list.every((query) => query.isSuccess && query.data !== undefined)) {
    // Every query has data here, so the mapped array matches T position by position
    return children(list.map((query) => query.data) as unknown as T);
  }

  return null;
}
